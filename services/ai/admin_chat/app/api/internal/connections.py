"""
POST /internal/connections/sync
GET  /internal/synced-connections  (Schema Sage backlog)

Internal endpoints called by Port 8400 when an org DB connection is created,
updated, tested, or revoked.  Never exposed through nginx.

SECURITY
────────
• Only callable from loopback (127.0.0.1 / ::1).
• Requires X-Internal-Secret header matching settings.INTERNAL_BRIDGE_SECRET.
• No org JWT is involved — this is pure service-to-service auth.
• Idempotent — receiving the same event twice does not duplicate state.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.platform_db import get_platform_db, is_platform_db_available
from app.services.connection_sync import handle_sync_event

logger = logging.getLogger("hiva.internal.connections")

router = APIRouter(prefix="/internal", tags=["internal"])

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


# ── Auth ──────────────────────────────────────────────────────────────────────

def _require_internal(request: Request) -> None:
    """Double-guard: loopback network + shared secret."""
    client_host = request.client.host if request.client else ""
    if client_host not in _LOOPBACK:
        logger.warning("Internal endpoint accessed from %s", client_host)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Internal endpoints are restricted to localhost.",
        )
    if not settings.INTERNAL_BRIDGE_SECRET:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="INTERNAL_BRIDGE_SECRET not configured.",
        )
    if request.headers.get("X-Internal-Secret", "") != settings.INTERNAL_BRIDGE_SECRET:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid internal secret.",
        )


# ── Models ────────────────────────────────────────────────────────────────────

class ConnectionSyncEvent(BaseModel):
    org_id: str
    connection_id: str
    action: str = Field(
        ...,
        description="created | updated | revoked | status_changed | tested",
    )
    db_type: str
    new_status: Optional[str] = None
    display_name: Optional[str] = None
    is_primary: bool = False


class SyncAck(BaseModel):
    status: str
    connection_id: str
    action_taken: str


# ── POST /internal/connections/sync ──────────────────────────────────────────

@router.post(
    "/connections/sync",
    response_model=SyncAck,
    summary="[INTERNAL] Receive connection sync event from Port 8400",
    include_in_schema=False,
)
async def sync_connection(
    event: ConnectionSyncEvent,
    request: Request,
) -> SyncAck:
    """
    Idempotent handler for connection lifecycle events emitted by Port 8400.

    On success returns immediately (HTTP 200) — schema crawl is dispatched
    in the background.  Port 8400's event emitter interprets any 2xx as
    delivery confirmation and will not retry.
    """
    _require_internal(request)

    if not is_platform_db_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Platform database not available — cannot process sync event.",
        )

    platform_pool = get_platform_db()

    await handle_sync_event(event.model_dump(), platform_pool)

    action_taken = "registry_updated"
    if event.action == "revoked" or event.new_status == "revoked":
        action_taken = "revoked_and_pool_evicted"
    elif event.new_status == "active" and event.action in ("created", "updated", "status_changed"):
        action_taken = "registry_updated_crawl_dispatched"

    logger.info(
        "Sync event processed: action=%s conn_id=%s org=%s result=%s",
        event.action, event.connection_id, event.org_id, action_taken,
    )

    return SyncAck(
        status="ok",
        connection_id=event.connection_id,
        action_taken=action_taken,
    )


# ── GET /internal/synced-connections ─────────────────────────────────────────

@router.get(
    "/synced-connections",
    summary="[INTERNAL] List synced connections for Schema Sage",
    include_in_schema=False,
)
async def list_synced_connections(
    request: Request,
    sage_status: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Return synced connections, optionally filtered by sage_onboarding_status.
    Schema Sage calls this to fetch its backlog of pending onboardings.

    Examples:
      GET /internal/synced-connections?sage_status=pending
    """
    _require_internal(request)

    if not is_platform_db_available():
        return []

    from app.repositories.synced_connection_repo import SyncedConnectionRepository
    repo = SyncedConnectionRepository(get_platform_db())

    if sage_status:
        # Filter by sage status
        rows = await repo.list_pending_sage()
        if sage_status != "pending":
            rows = [r for r in rows if r.get("sage_onboarding_status") == sage_status]
    else:
        # Return all pending crawls as a health check
        rows = await repo.list_pending_crawls()

    return rows


# ── POST /internal/connections/resync-all ─────────────────────────────────────

@router.post(
    "/connections/resync-all",
    summary="[INTERNAL] Re-sync all connections from Port 8400",
    include_in_schema=False,
)
async def resync_all_connections(request: Request) -> dict:
    """
    Pull the full non-revoked connection list from Port 8400 and upsert each
    into the synced_connections registry.  Recovers missed sync events that
    occurred while Port 8001 was down.

    Safe to call repeatedly — handle_sync_event() upserts are idempotent.
    No schema crawl is dispatched here unless the connection's new_status is
    'active' and the schema has not yet been crawled (handled inside
    handle_sync_event).
    """
    import httpx as _httpx

    _require_internal(request)

    if not is_platform_db_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Platform database not available.",
        )

    if not settings.INTERNAL_BRIDGE_SECRET:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="INTERNAL_BRIDGE_SECRET not configured.",
        )

    platform_pool = get_platform_db()
    list_url = f"{settings.PLATFORM_8400_INTERNAL_URL}/internal/connections/list"

    try:
        async with _httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                list_url,
                headers={"X-Internal-Secret": settings.INTERNAL_BRIDGE_SECRET},
            )
        if resp.status_code != 200:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Port 8400 /internal/connections/list returned {resp.status_code}.",
            )
        connections = resp.json()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not reach Port 8400: {type(exc).__name__}",
        )

    synced = 0
    skipped = 0
    errors: list = []

    for conn in connections:
        connection_id = conn.get("connection_id")
        if not connection_id:
            skipped += 1
            continue
        try:
            event = {
                "org_id": conn["org_id"],
                "connection_id": connection_id,
                "action": "created",
                "db_type": conn["db_type"],
                "new_status": conn.get("status", "active"),
                "display_name": conn.get("display_name", ""),
                "is_primary": conn.get("is_primary", False),
            }
            await handle_sync_event(event, platform_pool)
            synced += 1
        except Exception as exc:
            errors.append({"connection_id": connection_id, "error": str(exc)})

    logger.info(
        "resync-all complete: synced=%d skipped=%d errors=%d",
        synced, skipped, len(errors),
    )
    return {"synced": synced, "skipped": skipped, "errors": errors}
