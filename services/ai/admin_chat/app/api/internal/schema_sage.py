"""
Internal Schema Sage endpoints — NOT nginx-exposed, loopback + secret only.

POST /internal/schema-sage/onboard
POST /internal/schema-sage/query-context
POST /internal/schema-sage/rewrite
POST /internal/schema-sage/feedback
POST /internal/schema-sage/drift-check
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.platform_db import get_platform_db, is_platform_db_available

logger = logging.getLogger("hiva.internal.schema_sage")

router = APIRouter(prefix="/internal/schema-sage", include_in_schema=False)

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _require_internal(request: Request) -> None:
    """Double-guard: loopback network + shared secret."""
    client_host = request.client.host if request.client else ""
    if client_host not in _LOOPBACK:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not accessible externally")
    secret = request.headers.get("X-Internal-Secret", "")
    if settings.INTERNAL_BRIDGE_SECRET and secret != settings.INTERNAL_BRIDGE_SECRET:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid internal secret")


# ── Onboard ───────────────────────────────────────────────────────────────────

class OnboardRequest(BaseModel):
    connection_id: str
    org_id: str
    org_name: str = ""
    db_type: str = "mysql"
    schema_data: Dict[str, Any] = Field(default_factory=dict, alias="schema")

    model_config = {"populate_by_name": True}


@router.post("/onboard")
async def onboard(request: Request, body: OnboardRequest):
    _require_internal(request)

    if not is_platform_db_available():
        raise HTTPException(status_code=503, detail="Platform DB not available")

    try:
        from app.services.schema_sage.models import OnboardPayload, RawSchema
        from app.services.schema_sage.onboard_handler import handle_onboard_event

        # Parse the raw schema tables (using alias 'schema' → schema_data)
        raw_tables = body.schema_data.get("tables", [])
        payload = OnboardPayload.model_validate({
            "connection_id": body.connection_id,
            "org_id": body.org_id,
            "org_name": body.org_name,
            "db_type": body.db_type,
            "schema": {"tables": raw_tables},
        })
        result = await handle_onboard_event(payload, get_platform_db())
        return result.model_dump()
    except Exception as exc:
        logger.error("Onboard handler error: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))


# ── Query context ─────────────────────────────────────────────────────────────

class QueryContextRequest(BaseModel):
    connection_id: str
    org_id: str
    query: str
    top_k: int = 10


@router.post("/query-context")
async def query_context(request: Request, body: QueryContextRequest):
    _require_internal(request)

    if not is_platform_db_available():
        return {"fallback_mode": True, "sage_confidence": 0.0, "used_mapping_ids": []}

    try:
        from app.services.schema_sage import get_sage_context
        ctx = await get_sage_context(
            connection_id=body.connection_id,
            org_id=body.org_id,
            query=body.query,
            platform_pool=get_platform_db(),
            top_k=body.top_k,
        )
        return ctx
    except Exception as exc:
        logger.error("Query context error: %s", exc)
        return {"fallback_mode": True, "sage_confidence": 0.0, "used_mapping_ids": []}


# ── Rewrite ───────────────────────────────────────────────────────────────────

class RewriteRequest(BaseModel):
    connection_id: str
    org_id: str
    failed_sql: str
    error_message: str
    original_query: str
    mapping_ids_used: List[str] = Field(default_factory=list)


@router.post("/rewrite")
async def rewrite(request: Request, body: RewriteRequest):
    _require_internal(request)

    if not is_platform_db_available():
        return {"success": False, "attempt_detail": "platform DB unavailable"}

    try:
        from app.services.schema_sage import rewrite_sql
        result = await rewrite_sql(
            failed_sql=body.failed_sql,
            error_message=body.error_message,
            original_query=body.original_query,
            connection_id=body.connection_id,
            org_id=body.org_id,
            mapping_ids_used=body.mapping_ids_used,
            platform_pool=get_platform_db(),
        )
        return result
    except Exception as exc:
        logger.error("Rewrite error: %s", exc)
        return {"success": False, "attempt_detail": str(exc)}


# ── Feedback ──────────────────────────────────────────────────────────────────

class FeedbackRequest(BaseModel):
    connection_id: str
    org_id: str
    query_id: Optional[str] = None
    mapping_ids: List[str] = Field(default_factory=list)
    was_successful: bool
    failure_type: Optional[str] = None
    failure_detail: Optional[str] = None


@router.post("/feedback")
async def feedback(request: Request, body: FeedbackRequest):
    _require_internal(request)

    if not is_platform_db_available():
        return {"status": "skipped", "reason": "platform DB unavailable"}

    try:
        from app.services.schema_sage import record_feedback
        await record_feedback(
            connection_id=body.connection_id,
            org_id=body.org_id,
            was_successful=body.was_successful,
            query_id=body.query_id,
            mapping_ids=body.mapping_ids,
            failure_type=body.failure_type,
            failure_detail=body.failure_detail,
            platform_pool=get_platform_db(),
        )
        return {"status": "recorded"}
    except Exception as exc:
        logger.error("Feedback error: %s", exc)
        return {"status": "error", "detail": str(exc)}


# ── Drift check ───────────────────────────────────────────────────────────────

class DriftCheckRequest(BaseModel):
    connection_id: str
    org_id: str
    new_schema: Dict[str, Any] = Field(default_factory=dict, alias="new_schema")


@router.post("/drift-check")
async def drift_check(request: Request, body: DriftCheckRequest):
    _require_internal(request)

    if not is_platform_db_available():
        return {"status": "skipped", "reason": "platform DB unavailable"}

    try:
        from app.services.schema_discovery import get_cached_schema
        from app.services.schema_sage.drift_detector import diff_schemas, apply_drift

        platform_pool = get_platform_db()

        # Load old schema from cache
        old_schema = await get_cached_schema(body.connection_id, platform_pool)
        if not old_schema:
            return {"status": "skipped", "reason": "no cached schema to compare against"}

        report = diff_schemas(
            connection_id=body.connection_id,
            org_id=body.org_id,
            old_schema=old_schema,
            new_schema=body.new_schema,
        )

        changes_applied = await apply_drift(report, platform_pool)

        return {
            "status": "checked",
            "drift_report": {
                "breaking": [c.model_dump() for c in report.breaking],
                "additive": [c.model_dump() for c in report.additive],
                "cosmetic": [c.model_dump() for c in report.cosmetic],
            },
            "stale_count": len(report.breaking),
            "actions_taken": changes_applied,
        }
    except Exception as exc:
        logger.error("Drift check error: %s", exc)
        return {"status": "error", "detail": str(exc)}
