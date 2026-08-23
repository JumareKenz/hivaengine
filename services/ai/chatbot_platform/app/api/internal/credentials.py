"""
GET /internal/connections/{connection_id}/credentials

Returns plaintext credentials for a given connection so that Port 8001 can
build a connection pool without ever storing the credentials itself.

SECURITY INVARIANTS
───────────────────
• Only callable from loopback (127.0.0.1 / ::1).  Nginx has no rule for
  /internal/* — it falls through to the catch-all 404 block.  Port 8001's
  PlatformProxyMiddleware does NOT forward /internal/* paths.
• Requires X-Internal-Secret header matching settings.INTERNAL_BRIDGE_SECRET.
  Double-layered: network topology + application-level secret.
• Credentials (host, username, password) are NEVER logged.  Only conn_id and
  org_id appear in log lines.
• DEK is zeroed after decryption using _zero_bytes().
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel

from app.core.config import settings
from app.core.credential_crypto import get_crypto, is_crypto_available, _zero_bytes
from app.models.connection import OrgDbConnection
from app.api.deps import get_db

from fastapi import Depends
from sqlalchemy import select, and_
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger("hiva.platform.internal")

router = APIRouter(prefix="/internal", tags=["internal"])

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}

# librechat_adapter (self-service setup flow, app/setup/router.py) calls these endpoints via
# `host.docker.internal`, which Docker's bridge networking presents to this host process as
# the CALLING CONTAINER'S OWN bridge IP (e.g. 172.20.0.4), never translated to loopback — so
# a plain loopback-only check would always reject it. This one bridge network (the compose
# project's own `hiva_hiva_network`, confirmed via `docker network inspect`) is trusted
# specifically because it's not internet-reachable and the shared secret below is still
# required regardless — this widens the network layer of the "network + secret" pair, not a
# replacement for it.
import ipaddress

_TRUSTED_DOCKER_NETWORKS = [ipaddress.ip_network("172.20.0.0/16")]


def _is_trusted_host(client_host: str) -> bool:
    if client_host in _LOOPBACK:
        return True
    try:
        ip = ipaddress.ip_address(client_host)
    except ValueError:
        return False
    return any(ip in net for net in _TRUSTED_DOCKER_NETWORKS)


# ── Auth helpers ──────────────────────────────────────────────────────────────

def _require_internal(request: Request) -> None:
    """Enforce loopback-or-trusted-docker-network + shared secret. Raises 403/401 on violation."""
    # Network check
    client_host = request.client.host if request.client else ""
    if not _is_trusted_host(client_host):
        logger.warning(
            "Internal endpoint accessed from untrusted host: %s", client_host
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Internal endpoints are restricted to localhost.",
        )
    # Secret check
    if not settings.INTERNAL_BRIDGE_SECRET:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="INTERNAL_BRIDGE_SECRET is not configured on this service.",
        )
    provided = request.headers.get("X-Internal-Secret", "")
    if provided != settings.INTERNAL_BRIDGE_SECRET:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid internal secret.",
        )


# ── Response model ────────────────────────────────────────────────────────────

class PlaintextCredentials(BaseModel):
    connection_id: str
    org_id: str
    db_type: str
    host: str
    port: int
    database_name: str
    username: str
    password: str
    ssl_mode: str


# ── Endpoint ──────────────────────────────────────────────────────────────────

@router.get(
    "/connections/{connection_id}/credentials",
    response_model=PlaintextCredentials,
    summary="[INTERNAL] Return decrypted credentials for a connection",
    include_in_schema=False,
)
async def get_credentials(
    connection_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> PlaintextCredentials:
    """
    Decrypt and return the plaintext credentials for *connection_id*.

    Called exclusively by Port 8001's schema crawl worker when building a
    connection pool for a synced connection.  Credentials returned here are
    used in memory by Port 8001 and never persisted.

    Never call this endpoint from client code.
    """
    _require_internal(request)

    if not is_crypto_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Credential encryption is not configured on this service.",
        )

    result = await db.execute(
        select(OrgDbConnection).where(
            and_(
                OrgDbConnection.id == connection_id,
                OrgDbConnection.status != "revoked",
            )
        )
    )
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Connection not found.",
        )

    logger.info(
        "Internal credential request: conn_id=%s org_id=%s",
        connection_id, row.org_id,
    )

    crypto = get_crypto()
    dek = crypto.unwrap_dek(row.encryption_key_id, str(row.org_id))
    try:
        plain = crypto.decrypt_connection(
            {
                "host": row.host_encrypted,
                "database_name": row.database_name_encrypted,
                "username": row.username_encrypted,
                "password": row.encrypted_password,
            },
            dek,
        )
    finally:
        _zero_bytes(dek)

    return PlaintextCredentials(
        connection_id=str(row.id),
        org_id=str(row.org_id),
        db_type=row.db_type,
        host=plain["host"],
        port=row.port,
        database_name=plain["database_name"],
        username=plain["username"],
        password=plain["password"],
        ssl_mode=row.ssl_mode or "prefer",
    )


# ── GET /internal/connections/list ────────────────────────────────────────────

@router.get(
    "/connections/list",
    summary="[INTERNAL] List all non-revoked connections (metadata only, no credentials)",
    include_in_schema=False,
)
async def list_connections_internal(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """
    Return metadata (never credentials) for all non-revoked connections.
    Called by Port 8001's POST /internal/connections/resync-all to recover
    missed sync events when Port 8001 was down during connection creation.
    """
    _require_internal(request)

    result = await db.execute(
        select(
            OrgDbConnection.id,
            OrgDbConnection.org_id,
            OrgDbConnection.db_type,
            OrgDbConnection.display_name,
            OrgDbConnection.is_primary,
            OrgDbConnection.status,
        ).where(OrgDbConnection.status != "revoked")
    )
    rows = result.all()
    return [
        {
            "connection_id": str(r.id),
            "org_id": str(r.org_id),
            "db_type": r.db_type,
            "display_name": r.display_name,
            "is_primary": r.is_primary,
            "status": r.status,
        }
        for r in rows
    ]
