"""
DHIS2 REST API connection management.

POST   /api/v1/portal/connection/dhis2          - create + auto-test
GET    /api/v1/portal/connection/dhis2          - list org's DHIS2 connections
DELETE /api/v1/portal/connection/dhis2/{id}     - soft-delete (status=revoked)
POST   /api/v1/portal/connection/dhis2/{id}/test - retest existing connection

Auth: X-API-Key (org_admin required for create/delete; org_member for list).
Credentials are encrypted at rest with CredentialCrypto (same as org_db_connections).
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import ipaddress
import re
from urllib.parse import urlparse, urlunparse

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator

from app.api.v1.agency.auth import OrgUser, require_org_admin_scoped, require_org_member_scoped
from app.core.credential_crypto import get_crypto, _zero_bytes
from app.core.platform_db import get_platform_db, is_platform_db_available

_require_dhis2_admin = require_org_admin_scoped("dhis2")
_require_dhis2_member = require_org_member_scoped("dhis2")

logger = logging.getLogger("hiva.portal.connections")

router = APIRouter()

# Private / reserved IP ranges that must never be contacted server-side.
_PRIVATE_NETWORKS = [
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),  # link-local / AWS metadata
    ipaddress.ip_network("100.64.0.0/10"),   # shared address space
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
]
_BLOCKED_HOSTS = frozenset({"localhost", "0.0.0.0", "[::]", "::"})


def _dhis2_base_url(url: str) -> str:
    """Return a clean base URL, stripping query strings, fragments, and any /api/... path suffix."""
    parsed = urlparse(url)
    path = parsed.path
    if "/api/" in path:
        path = path[:path.index("/api/")]
    elif path.endswith("/api"):
        path = path[:-4]
    path = path.rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def _validate_dhis2_url(url: str) -> str:
    """Reject non-HTTP(S) schemes, private/internal targets, and query strings."""
    try:
        parsed = urlparse(url)
    except Exception:
        raise ValueError("Invalid URL")

    if parsed.scheme not in ("http", "https"):
        raise ValueError("URL must use http or https scheme")

    host = parsed.hostname or ""
    if not host:
        raise ValueError("URL must contain a hostname")

    if host.lower() in _BLOCKED_HOSTS:
        raise ValueError("URL must not target localhost or reserved hosts")

    if parsed.query or parsed.fragment:
        raise ValueError(
            "URL must be a base URL (e.g. https://dhis2.example.org) — "
            "remove any query string or fragment"
        )

    try:
        addr = ipaddress.ip_address(host)
        for net in _PRIVATE_NETWORKS:
            if addr in net:
                raise ValueError("URL must not target a private or reserved IP address")
    except ValueError as exc:
        # Re-raise our own messages; a ValueError from ip_address() just means
        # the host is a hostname (not an IP), which is fine.
        if "URL must" in str(exc):
            raise
    return url


# ── Models ────────────────────────────────────────────────────────────────────

class Dhis2ConnectionIn(BaseModel):
    display_name: str = Field(..., min_length=1, max_length=255)
    dhis2_url: str = Field(..., description="Base URL of the DHIS2 instance, e.g. https://play.dhis2.org/40")
    username: str = Field(..., min_length=1, max_length=255)
    password: str = Field(..., min_length=1, max_length=1024)

    @field_validator("dhis2_url")
    @classmethod
    def validate_dhis2_url(cls, v: str) -> str:
        _validate_dhis2_url(v)
        # Always store as clean base URL (strip /api/... suffixes)
        return _dhis2_base_url(v)


class Dhis2ConnectionOut(BaseModel):
    id: str
    org_id: str
    display_name: str
    dhis2_url: str
    status: str
    server_version: Optional[str] = None
    last_tested_at: Optional[str] = None
    last_test_error: Optional[str] = None
    created_at: str
    updated_at: str


class Dhis2TestResult(BaseModel):
    success: bool
    message: str
    server_version: Optional[str] = None


# ── Platform DB guard ─────────────────────────────────────────────────────────

def _require_platform_db():
    if not is_platform_db_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Platform database unavailable",
        )


# ── DHIS2 connectivity test ───────────────────────────────────────────────────

async def _test_dhis2(dhis2_url: str, username: str, password: str) -> Dict[str, Any]:
    try:
        import httpx
    except ImportError:
        return {"success": False, "message": "httpx not installed"}

    url = _dhis2_base_url(dhis2_url) + "/api/system/info.json"
    try:
        async with httpx.AsyncClient(auth=(username, password), timeout=15, follow_redirects=True) as client:
            resp = await client.get(url)
        if resp.status_code == 401:
            return {"success": False, "message": "DHIS2 rejected credentials (401)"}
        if resp.status_code == 403:
            return {"success": False, "message": "DHIS2 credentials lack API access (403)"}
        resp.raise_for_status()
        info = resp.json()
        version = info.get("version") or info.get("systemVersion")
        return {"success": True, "message": "Connected", "server_version": version}
    except Exception as exc:
        return {"success": False, "message": f"Connection failed: {exc}"}


# ── Row → out ─────────────────────────────────────────────────────────────────

def _row_to_out(row: Dict[str, Any]) -> Dhis2ConnectionOut:
    def _iso(v):
        if v is None:
            return None
        if isinstance(v, datetime):
            return v.isoformat()
        return str(v)

    return Dhis2ConnectionOut(
        id=row["id"],
        org_id=row["org_id"],
        display_name=row["display_name"],
        dhis2_url=row["dhis2_url"],
        status=row["status"],
        server_version=row.get("server_version"),
        last_tested_at=_iso(row.get("last_tested_at")),
        last_test_error=row.get("last_test_error"),
        created_at=_iso(row["created_at"]),
        updated_at=_iso(row["updated_at"]),
    )


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post(
    "/connection/dhis2",
    response_model=Dhis2ConnectionOut,
    status_code=status.HTTP_201_CREATED,
    summary="Register a DHIS2 REST API connection",
)
async def create_dhis2_connection(
    body: Dhis2ConnectionIn,
    user: OrgUser = Depends(_require_dhis2_admin),
    _: None = Depends(_require_platform_db),
) -> Dhis2ConnectionOut:
    crypto = get_crypto()
    pool = get_platform_db()
    conn_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)

    # Encrypt credentials
    dek = crypto.generate_dek()
    try:
        username_enc = crypto.encrypt_field(body.username, dek)
        password_enc = crypto.encrypt_field(body.password, dek)
        key_id = crypto.wrap_dek(dek, user.org_id)
    finally:
        _zero_bytes(dek)

    async with pool.acquire() as db:
        await db.execute(
            """
            INSERT INTO dhis2_connections
                (id, org_id, display_name, dhis2_url,
                 username_encrypted, password_encrypted, encryption_key_id,
                 status, created_by, created_at, updated_at)
            VALUES ($1,$2,$3,$4,$5,$6,$7,'testing',$8,$9,$9)
            """,
            conn_id, user.org_id, body.display_name, body.dhis2_url,
            username_enc, password_enc, key_id,
            user.user_id, now,
        )

    # Auto-test (non-blocking on failure)
    test = await _test_dhis2(body.dhis2_url, body.username, body.password)
    new_status = "active" if test["success"] else "error"
    tested_at = datetime.now(timezone.utc)
    error_msg = None if test["success"] else test["message"]
    server_ver = test.get("server_version")

    async with pool.acquire() as db:
        await db.execute(
            """
            UPDATE dhis2_connections
               SET status=$1, last_tested_at=$2, last_test_error=$3,
                   server_version=$4, updated_at=$2
             WHERE id=$5
            """,
            new_status, tested_at, error_msg, server_ver, conn_id,
        )
        row = await db.fetchrow("SELECT * FROM dhis2_connections WHERE id=$1", conn_id)

    # Kick off DHIS2 metadata seeding in the background (non-blocking)
    if test["success"]:
        asyncio.create_task(
            _seed_metadata_bg(conn_id, user.org_id, body.dhis2_url, body.username, body.password)
        )

    return _row_to_out(dict(row))


async def _seed_metadata_bg(
    conn_id: str, org_id: str, dhis2_url: str, username: str, password: str
) -> None:
    """
    Seed both Schema Sage glossary entries AND the UI metadata cache.
    The glossary enables NL→SQL queries; the cache populates dropdowns.
    """
    try:
        from app.services.dhis2_metadata import seed_dhis2_metadata
        from app.services.dhis2_metadata_cache import get_dhis2_metadata_cache

        pool = get_platform_db()

        # 1. Seed Schema Sage glossary for NL→SQL
        await seed_dhis2_metadata(
            connection_id=conn_id,
            org_id=org_id,
            dhis2_api_url=dhis2_url,
            username=username,
            password=password,
            platform_pool=pool,
        )

        # 2. Populate UI metadata cache for dropdowns
        cache = get_dhis2_metadata_cache()
        result = await cache.fetch_and_cache_metadata(
            dhis2_url=dhis2_url,
            username=username,
            password=password,
            connection_id=conn_id,
        )

        if result.get("success"):
            logger.info(
                "Metadata cache populated for conn=%s: %d indicators, %d data elements, %d org units",
                conn_id, result.get("indicators", 0), result.get("data_elements", 0), result.get("org_units", 0)
            )
        else:
            logger.warning(
                "Metadata cache population failed for conn=%s: %s",
                conn_id, result.get("errors", ["Unknown error"])
            )

    except Exception as exc:
        logger.warning("Background DHIS2 metadata seed failed conn=%s: %s", conn_id, exc)


@router.get(
    "/connection/dhis2",
    response_model=List[Dhis2ConnectionOut],
    summary="List DHIS2 connections for the caller's org",
)
async def list_dhis2_connections(
    user: OrgUser = Depends(_require_dhis2_member),
    _: None = Depends(_require_platform_db),
) -> List[Dhis2ConnectionOut]:
    pool = get_platform_db()
    async with pool.acquire() as db:
        rows = await db.fetch(
            """
            SELECT * FROM dhis2_connections
             WHERE org_id = $1 AND status <> 'revoked'
             ORDER BY created_at DESC
            """,
            user.org_id,
        )
    return [_row_to_out(dict(r)) for r in rows]


@router.post(
    "/connection/dhis2/{conn_id}/test",
    response_model=Dhis2TestResult,
    summary="Re-test an existing DHIS2 connection",
)
async def test_dhis2_connection(
    conn_id: str,
    user: OrgUser = Depends(_require_dhis2_admin),
    _: None = Depends(_require_platform_db),
) -> Dhis2TestResult:
    row = await _get_row_or_404(conn_id, user.org_id)
    username, password = _decrypt_creds(row, user.org_id)

    test = await _test_dhis2(row["dhis2_url"], username, password)
    new_status = "active" if test["success"] else "error"
    now = datetime.now(timezone.utc)

    pool = get_platform_db()
    async with pool.acquire() as db:
        await db.execute(
            """
            UPDATE dhis2_connections
               SET status=$1, last_tested_at=$2, last_test_error=$3,
                   server_version=$4, updated_at=$2
             WHERE id=$5
            """,
            new_status, now,
            None if test["success"] else test["message"],
            test.get("server_version"), conn_id,
        )

    return Dhis2TestResult(
        success=test["success"],
        message=test["message"],
        server_version=test.get("server_version"),
    )


@router.post(
    "/connection/dhis2/{conn_id}/refresh-metadata",
    status_code=status.HTTP_200_OK,
    summary="Refresh metadata cache for a DHIS2 connection",
)
async def refresh_dhis2_metadata(
    conn_id: str,
    user: OrgUser = Depends(_require_dhis2_admin),
    _: None = Depends(_require_platform_db),
) -> Dict[str, Any]:
    """
    Manually trigger metadata cache refresh for an existing connection.
    Useful when DHIS2 instance has new indicators/org units, or if the
    initial cache population failed.
    """
    row = await _get_row_or_404(conn_id, user.org_id)
    username, password = _decrypt_creds(row, user.org_id)

    from app.services.dhis2_metadata_cache import get_dhis2_metadata_cache
    cache = get_dhis2_metadata_cache()

    result = await cache.fetch_and_cache_metadata(
        dhis2_url=row["dhis2_url"],
        username=username,
        password=password,
        connection_id=conn_id,
    )

    if result.get("success"):
        return {
            "success": True,
            "message": "Metadata cache refreshed successfully",
            "indicators": result.get("indicators", 0),
            "data_elements": result.get("data_elements", 0),
            "org_units": result.get("org_units", 0),
        }
    else:
        return {
            "success": False,
            "message": "Metadata cache refresh failed",
            "errors": result.get("errors", []),
        }


@router.delete(
    "/connection/dhis2/{conn_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke a DHIS2 connection",
)
async def delete_dhis2_connection(
    conn_id: str,
    user: OrgUser = Depends(_require_dhis2_admin),
    _: None = Depends(_require_platform_db),
) -> None:
    await _get_row_or_404(conn_id, user.org_id)
    pool = get_platform_db()
    now = datetime.now(timezone.utc)
    async with pool.acquire() as db:
        await db.execute(
            "UPDATE dhis2_connections SET status='revoked', updated_at=$1 WHERE id=$2",
            now, conn_id,
        )


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _get_row_or_404(conn_id: str, org_id: str) -> Dict[str, Any]:
    pool = get_platform_db()
    async with pool.acquire() as db:
        row = await db.fetchrow(
            "SELECT * FROM dhis2_connections WHERE id=$1 AND org_id=$2 AND status<>'revoked'",
            conn_id, org_id,
        )
    if not row:
        raise HTTPException(status_code=404, detail="DHIS2 connection not found")
    return dict(row)


def _decrypt_creds(row: Dict[str, Any], org_id: str):
    crypto = get_crypto()
    dek = crypto.unwrap_dek(row["encryption_key_id"], org_id)
    try:
        username = crypto.decrypt_field(row["username_encrypted"], dek)
        password = crypto.decrypt_field(row["password_encrypted"], dek)
    finally:
        _zero_bytes(dek)
    return username, password
