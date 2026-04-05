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
