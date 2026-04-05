"""
/api/v1/agency/chat – Natural-language query endpoint for org-owned databases.

Endpoint
────────
POST /api/v1/agency/chat/query

Request body (ChatQueryIn)
──────────────────────────
  query          Natural-language question (required).
  connection_id  Which org DB to query (optional → legacy HIP MySQL fallback).
  session_id     Conversation session key for multi-turn context (optional).
  narrate        Whether to include an LLM narrative summary (default True).

Response body (ChatQueryOut)
─────────────────────────────
  success            bool
  answer             LLM narrative (or None)
  data               List of row dicts (or None on error)
  sql_query          Sanitised SQL that was executed (or None)
  visualization_type Hint for frontend chart type (or None)
  execution_ms       Total pipeline latency in ms
  confidence         LLM confidence score (0.0–1.0)
  session_id         Echo the session_id
  query_id           Audit log entry UUID
  error              Error message (or None on success)
  row_count          Number of rows returned

Rate limiting
─────────────
Sliding window: settings.ORG_CHAT_RATE_LIMIT_PER_HOUR requests per org per hour.
When exceeded returns HTTP 429 with X-RateLimit-Remaining and X-RateLimit-Reset headers.

Legacy fallback
───────────────
If connection_id is absent, a 400 is returned because this endpoint is
exclusively for org-DB queries. The legacy /api/v1/admin/query endpoint
handles HIP MySQL queries.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.platform_db import get_platform_db, is_platform_db_available
from app.core.connection_manager import get_connection_manager

from .auth import OrgUser, require_org_member

logger = logging.getLogger("hiva.agency.chat")

# ── Translation middleware (lazy init) ────────────────────────────────────────

_translation_mw = None


def _get_translation_mw():
    global _translation_mw
    if _translation_mw is None:
        try:
            from shared.middleware.translation import TranslationMiddleware
            if settings.GROQ_API_KEY:
                redis_client = _get_redis()
                _translation_mw = TranslationMiddleware(
                    groq_api_key=settings.GROQ_API_KEY,
                    redis_client=redis_client,
                    session_ttl=settings.REDIS_CACHE_DEFAULT_TTL,
                )
        except Exception as exc:
            logger.warning("Translation middleware unavailable: %s", exc)
    return _translation_mw

router = APIRouter()


# ── Request / response models ─────────────────────────────────────────────────

class ChatQueryIn(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000, description="Natural-language question")
    connection_id: Optional[str] = Field(None, description="Org DB connection UUID (required for org-DB path)")
    session_id: Optional[str] = Field(None, description="Conversation session key for multi-turn context")
    narrate: bool = Field(True, description="Include LLM narrative summary in response")


class ChatQueryOut(BaseModel):
    success: bool
    answer: Optional[str] = None
    data: Optional[List[Dict[str, Any]]] = None
    sql_query: Optional[str] = None
    visualization_type: Optional[str] = None
    execution_ms: int
    confidence: float = 0.0
    session_id: Optional[str] = None
    query_id: Optional[str] = None
    error: Optional[str] = None
    row_count: int = 0


# ── Visualization hint ────────────────────────────────────────────────────────

def _guess_viz_type(data: Optional[List[Dict[str, Any]]], sql: Optional[str]) -> Optional[str]:
    """
    Return a simple visualization hint for the frontend based on result shape.
    Returns None when the data shape is ambiguous.
    """
    if not data or not sql:
        return None
    sql_upper = sql.upper()
    cols = list(data[0].keys()) if data else []
    num_cols = len(cols)
    num_rows = len(data)

    if "GROUP BY" in sql_upper and num_rows > 1:
        if num_cols == 2:
            return "bar_chart"
        if num_cols >= 3:
            return "table"
    if "COUNT" in sql_upper and num_cols == 1:
        return "stat_card"
    if num_rows > 1 and num_cols == 2 and "date" in " ".join(cols).lower():
        return "line_chart"
    if num_rows > 10:
        return "table"
    return None


# ── Main endpoint ─────────────────────────────────────────────────────────────

@router.post(
    "/query",
    response_model=ChatQueryOut,
    summary="Natural-language query against an org's database",
    status_code=status.HTTP_200_OK,
)
async def chat_query(
    body: ChatQueryIn,
    request: Request,
    response: Response,
    user: OrgUser = Depends(require_org_member),
) -> ChatQueryOut:
    """
    Run a natural-language query against the organisation's registered database.

    ``connection_id`` must be provided; use ``GET /api/v1/agency/connections``
    to list the org's registered connections.

    Rate limited to ``ORG_CHAT_RATE_LIMIT_PER_HOUR`` requests per org per hour.
    """
    # ── Guard: platform DB required ───────────────────────────────────────────
    if not is_platform_db_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Platform database is not configured. Contact your administrator.",
        )

    # ── Resolve connection_id: explicit > primary > error ─────────────────────
    connection_id = body.connection_id
    if not connection_id:
        # Try to find the org's primary synced connection automatically
        if is_platform_db_available():
            try:
                from app.repositories.synced_connection_repo import SyncedConnectionRepository
                sync_repo = SyncedConnectionRepository(get_platform_db())
                primary = await sync_repo.get_primary(user.org_id)
                if primary:
                    connection_id = primary["connection_id"]
                    logger.info(
                        "Auto-selected primary connection %s for org %s",
                        connection_id, user.org_id,
                    )
                else:
                    # Return list of available connections for the frontend to surface
                    available = await sync_repo.list_active(user.org_id)
                    conn_list = [
                        {"connection_id": c["connection_id"], "display_name": c["display_name"],
                         "db_type": c["db_type"]}
                        for c in available
                    ]
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail={
                            "message": (
                                "connection_id is required. "
                                "No primary database is configured for your organisation."
                            ),
                            "available_connections": conn_list,
                        },
                    )
            except HTTPException:
                raise
            except Exception as exc:
                logger.warning("Primary connection lookup failed: %s", exc)
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "connection_id is required. "
                        "Use GET /api/v1/agency/connections to list your registered databases."
                    ),
                )
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "connection_id is required. "
                    "Use GET /api/v1/agency/connections to list your registered databases."
                ),
            )

    # ── Per-org rate limiting ─────────────────────────────────────────────────
    redis_client = _get_redis()
    platform_pool = get_platform_db() if is_platform_db_available() else None

    from app.core.rate_limiter import get_org_rate_limits
    chat_limit, _ = await get_org_rate_limits(
        org_id=user.org_id,
        platform_pool=platform_pool,
        redis_client=redis_client,
        default_chat=settings.ORG_CHAT_RATE_LIMIT_PER_HOUR,
        default_insight=settings.ORG_INSIGHT_RATE_LIMIT_PER_HOUR,
    )

    allowed, remaining, reset_after = await _check_rate_limit(
        redis_client, user.org_id, "chat", chat_limit
    )
    response.headers["X-RateLimit-Limit"] = str(chat_limit)
    response.headers["X-RateLimit-Remaining"] = str(remaining)
    response.headers["X-RateLimit-Reset"] = str(reset_after)

    if not allowed:
        # Record rate-limit hit metric
        try:
            from app.core.prometheus_metrics import agency_metrics
            agency_metrics.record_rate_limit_hit(org_id=user.org_id, endpoint="chat")
        except Exception:
            pass
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Rate limit exceeded: {chat_limit} queries per hour. "
                f"Retry after {reset_after}s."
            ),
        )

    # ── Session ID ────────────────────────────────────────────────────────────
    session_id = body.session_id or str(uuid.uuid4())

    # ── Run pipeline ──────────────────────────────────────────────────────────
    try:
        from app.services.org_sql_pipeline import OrgSQLGenerationPipeline
        from app.core.credential_crypto import get_crypto

        pipeline = OrgSQLGenerationPipeline(
            platform_pool=get_platform_db(),
            connection_manager=get_connection_manager(),
            crypto=get_crypto(),
        )

        # ── Translation sandwich (narrative only — raw data/SQL untouched) ────
        mw = _get_translation_mw()
        inner_result_holder: list = [None]

        async def _sql_service_fn(translated_query: str) -> str:
            inner_result_holder[0] = await pipeline.run(
                query=translated_query,
                org_id=user.org_id,
                connection_id=connection_id,
                session_id=session_id,
                user_id=user.user_id,
                max_rows=settings.ORG_QUERY_MAX_ROWS,
                narrate=body.narrate,
            )
            return inner_result_holder[0].answer or ""

        if mw:
            tr = await mw.process(
                session_id=session_id,
                user_message=body.query,
                service_fn=_sql_service_fn,
                translate_narrative_only=True,
                narrative_extractor=lambda r: r,
                narrative_injector=lambda _full, translated: translated,
            )
            result = inner_result_holder[0]
            translated_answer = tr.response_translated if result.answer else result.answer
        else:
            result = await pipeline.run(
                query=body.query,
                org_id=user.org_id,
                connection_id=connection_id,
                session_id=session_id,
                user_id=user.user_id,
                max_rows=settings.ORG_QUERY_MAX_ROWS,
                narrate=body.narrate,
            )
            translated_answer = result.answer

    except Exception as exc:
        logger.error("Pipeline exception for org %s: %s", user.org_id, exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Query execution failed: {exc}",
        )

    viz_type = _guess_viz_type(result.data, result.sql_query)

    return ChatQueryOut(
        success=result.success,
        answer=translated_answer,
        data=result.data,
        sql_query=result.sql_query,
        visualization_type=viz_type,
        execution_ms=result.execution_ms,
        confidence=result.confidence,
        session_id=session_id,
        query_id=result.query_id,
        error=result.error,
        row_count=result.row_count,
    )


# ── Helpers ───────────────────────────────────────────────────────────────────

def _get_redis():
    """Return the Redis client from the QueryCache singleton (or None)."""
    try:
        from app.core.redis_cache import get_query_cache
        cache = get_query_cache()
        if cache and cache.is_available:
            return cache._client
    except Exception:
        pass
    return None


async def _check_rate_limit(redis_client, org_id: str, action: str, limit: int):
    from app.core.rate_limiter import check_and_record
    return await check_and_record(
        redis_client,
        org_id=org_id,
        action=action,
        limit=limit,
        window_seconds=3600,
    )
