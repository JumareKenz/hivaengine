"""
DHIS2 Chat Endpoint - Natural language queries against DHIS2.

POST /api/v1/portal/chat/query     - Natural language query (single turn)
POST /api/v1/portal/chat/session   - Get session context

This endpoint mirrors the agency chat format so it can work with
the existing chat UI.

Response format:
{
  "success": true,
  "answer": "LLM narrative",
  "data": [...],           // raw data for charts
  "sql_query": null,       // N/A for DHIS2 (we use analytics API)
  "visualization_type": "table|chart|map",
  "execution_ms": 123,
  "confidence": 0.85,
  "session_id": "abc-123",
  "query_id": "uuid",
  "error": null,
  "row_count": 10
}
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import time
from collections import OrderedDict

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.v1.agency.auth import OrgUser, require_org_member_scoped
from app.core.config import settings
from app.core.platform_db import get_platform_db, is_platform_db_available
from app.core.rate_limiter import check_and_record, get_org_rate_limits

from app.services.dhis2_nl_query import get_dhis2_nl_query

# The actual end-to-end chat interaction (unlike nlq.py's lower-level interpret/parse/resolve
# steps for the NLQ widget) — this is what produces a real trend/indicator answer to the user,
# DHIS2 Intelligence's core value.
_require_dhis2 = require_org_member_scoped(
    "dhis2", hiu_category="analytics_intelligence", hiu_action="trend_analysis",
)


def _get_redis():
    try:
        from app.core.redis_cache import get_query_cache
        cache = get_query_cache()
        if cache and cache.is_available:
            return cache._client
    except Exception:
        pass
    return None

logger = logging.getLogger("hiva.portal.chat")

router = APIRouter()

_SESSION_TTL = 3600        # seconds a session is kept alive
_SESSION_MAX_ENTRIES = 500 # guard against unbounded growth


class _SessionStore:
    """Lightweight in-memory session store with TTL eviction."""

    def __init__(self, ttl: int = _SESSION_TTL, max_entries: int = _SESSION_MAX_ENTRIES):
        self._ttl = ttl
        self._max = max_entries
        self._data: "OrderedDict[str, dict]" = OrderedDict()

    def get(self, session_id: str) -> Optional[Dict[str, Any]]:
        entry = self._data.get(session_id)
        if entry is None:
            return None
        if time.monotonic() - entry["_ts"] > self._ttl:
            self._data.pop(session_id, None)
            return None
        return {k: v for k, v in entry.items() if k != "_ts"}

    def set(self, session_id: str, data: Dict[str, Any]) -> None:
        self._data.pop(session_id, None)  # move to end on update
        if len(self._data) >= self._max:
            self._data.popitem(last=False)  # evict oldest
        self._data[session_id] = {**data, "_ts": time.monotonic()}


_sessions = _SessionStore()


# ── Models ────────────────────────────────────────────────────────────────────


class Dhis2ChatQueryIn(BaseModel):
    """Input for DHIS2 chat query - mirrors agency chat format."""
    connection_id: str = Field(..., description="DHIS2 connection ID")
    query: str = Field(..., min_length=1, max_length=1000, description="Natural language question")
    session_id: Optional[str] = Field(None, description="Session ID for multi-turn context")
    narrate: bool = Field(True, description="Include LLM narrative summary")
    include_debug: bool = Field(False, description="Include debug info (org_admin only)")


class Dhis2ChatQueryOut(BaseModel):
    """Output for DHIS2 chat query - mirrors agency chat format."""
    success: bool
    answer: Optional[str] = None
    data: Optional[List[Dict[str, Any]]] = None
    data_column_names: Optional[List[str]] = None
    sql_query: Optional[str] = None  # Always null for DHIS2 - we use analytics API
    visualization_type: Optional[str] = None
    execution_ms: int = 0
    confidence: float = 0.0
    show_confidence: bool = False
    session_id: str
    query_id: str
    error: Optional[str] = None
    row_count: int = 0
    persistence_error: Optional[str] = None


# ── Helpers ────────────────────────────────────────────────────────────────────


def _user_wants_table(question: str) -> bool:
    """Return True if the question signals the user wants tabular data."""
    q = question.lower()
    return any(signal in q for signal in (
        "show me", "list", "table", "breakdown", "detail", "all",
        "give me", "what are", "display",
    ))


def _require_platform_db():
    if not is_platform_db_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Platform database unavailable",
        )


async def _get_active_connection(connection_id: str, org_id: str) -> Dict[str, Any]:
    """Get an active DHIS2 connection or raise 404."""
    pool = get_platform_db()
    async with pool.acquire() as db:
        row = await db.fetchrow(
            """
            SELECT id, display_name, dhis2_url, status
            FROM dhis2_connections
            WHERE id = $1 AND org_id = $2 AND status = 'active'
            """,
            connection_id, org_id,
        )
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="DHIS2 connection not found or not active",
        )
    return dict(row)


def _guess_visualization(rows: List[List], headers: List[Dict]) -> Optional[str]:
    """Guess appropriate visualization type based on data."""
    if not rows or not headers:
        return None

    # If we have geo data (org units with coordinates), could be map
    # For now, default to table
    if len(rows) > 20:
        return "chart"  # Chart better for many rows
    return "table"


async def _persist_chat_turn(
    session_id: str,
    user_id: str,
    org_id: str,
    connection_id: str,
    user_message: str,
    assistant_message: str,
    query_id: str,
    metadata: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """
    Persist a user+assistant message pair to the chat_sessions table.

    Creates the session row if it doesn't exist (upsert on first turn).
    Returns None on success, or an error string on failure.
    """
    import json
    import re

    if not is_platform_db_available():
        return "Platform database unavailable"

    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()

    user_msg = {
        "id": str(uuid.uuid4()),
        "role": "user",
        "content": user_message,
        "timestamp": now_iso,
    }
    assistant_msg = {
        "id": str(uuid.uuid4()),
        "role": "assistant",
        "content": assistant_message,
        "timestamp": now_iso,
        "metadata": {"query_id": query_id, **(metadata or {})},
    }
    messages_json = json.dumps([user_msg, assistant_msg])

    pool = get_platform_db()

    try:
        async with pool.acquire() as db:
            # Check if session exists
            exists = await db.fetchval(
                "SELECT 1 FROM chat_sessions WHERE id = $1 AND user_id = $2",
                session_id,
                user_id,
            )

            if exists:
                # Append both messages
                await db.execute(
                    """
                    UPDATE chat_sessions
                    SET messages = messages || $1::jsonb,
                        updated_at = $2
                    WHERE id = $3
                    """,
                    messages_json,
                    now,
                    session_id,
                )
            else:
                # Create session with these messages as the initial content
                # Auto-generate title from first user message
                text = re.sub(r'[*_#\[\]`]', '', user_message).strip()
                title = (text[:60].rsplit(' ', 1)[0] + '...') if len(text) > 60 else text
                title = title or "New Chat"

                await db.execute(
                    """
                    INSERT INTO chat_sessions
                        (id, user_id, org_id, connection_id, title, messages, created_at, updated_at)
                    VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $7)
                    """,
                    session_id,
                    user_id,
                    org_id,
                    connection_id,
                    title,
                    messages_json,
                    now,
                )
    except Exception as exc:
        logger.error("Failed to persist chat turn for session %s: %s", session_id, exc)
        return str(exc)

    return None


# ── Chat Endpoint ───────────────────────────────────────────────────────────


@router.post(
    "/chat/query",
    response_model=Dhis2ChatQueryOut,
    summary="Natural language query against DHIS2 (chat format)",
)
async def chat_query(
    body: Dhis2ChatQueryIn,
    request: Request,
    response: Response,
    user: OrgUser = Depends(_require_dhis2),
    _: None = Depends(_require_platform_db),
) -> Dhis2ChatQueryOut:
    """
    Query DHIS2 using natural language, returning results in the same
    format as the agency chat endpoint for UI compatibility.
    """
    start_time = datetime.now(timezone.utc)

    # Per-org rate limiting (mirrors agency chat pattern)
    redis_client = _get_redis()
    platform_pool = get_platform_db() if is_platform_db_available() else None
    chat_limit, _ = await get_org_rate_limits(
        org_id=user.org_id,
        platform_pool=platform_pool,
        redis_client=redis_client,
        default_chat=settings.ORG_CHAT_RATE_LIMIT_PER_HOUR,
        default_insight=settings.ORG_INSIGHT_RATE_LIMIT_PER_HOUR,
    )
    allowed, remaining, reset_after = await check_and_record(
        redis_client, org_id=user.org_id, action="portal_chat",
        limit=chat_limit, window_seconds=3600,
    )
    _rl_headers = {
        "X-RateLimit-Limit": str(chat_limit),
        "X-RateLimit-Remaining": str(remaining),
        "X-RateLimit-Reset": str(reset_after),
    }
    response.headers.update(_rl_headers)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Rate limit exceeded: {chat_limit} queries per hour. Retry after {reset_after}s.",
            headers=_rl_headers,
        )

    # Verify connection belongs to org and is active (re-raise with RL headers)
    try:
        conn = await _get_active_connection(body.connection_id, user.org_id)
    except HTTPException as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.detail,
            headers=_rl_headers,
        )

    # Generate session ID if not provided
    session_id = body.session_id or str(uuid.uuid4())

    # Execute the natural language query
    nl_service = get_dhis2_nl_query()

    try:
        result = await nl_service.query(
            connection_id=body.connection_id,
            org_id=user.org_id,
            question=body.query,
        )
    except Exception as exc:
        logger.error(f"DHIS2 chat query failed for org {user.org_id}: {exc}", exc_info=True)
        error_msg = "Unable to process your query at this time. Please try again or rephrase your question."
        query_id = str(uuid.uuid4())
        await _persist_chat_turn(
            session_id=session_id,
            user_id=user.user_id,
            org_id=user.org_id,
            connection_id=body.connection_id,
            user_message=body.query,
            assistant_message=error_msg,
            query_id=query_id,
            metadata={"error": True},
        )
        return Dhis2ChatQueryOut(
            success=False,
            session_id=session_id,
            query_id=query_id,
            error=error_msg,
            execution_ms=int((datetime.now(timezone.utc) - start_time).total_seconds() * 1000),
        )

    # Calculate execution time
    execution_ms = int((datetime.now(timezone.utc) - start_time).total_seconds() * 1000)

    # Check if query succeeded
    if not result.get("success"):
        error_answer = result.get("error") or "Query did not return results."
        query_id = str(uuid.uuid4())
        await _persist_chat_turn(
            session_id=session_id,
            user_id=user.user_id,
            org_id=user.org_id,
            connection_id=body.connection_id,
            user_message=body.query,
            assistant_message=error_answer,
            query_id=query_id,
            metadata={"error": True},
        )
        return Dhis2ChatQueryOut(
            success=False,
            answer=error_answer,
            session_id=session_id,
            query_id=query_id,
            error=error_answer,
            execution_ms=execution_ms,
            confidence=0.0,
        )

    # Format response to match agency chat structure
    rows = result.get("rows", [])
    headers = result.get("headers", [])
    metadata = result.get("metadata", {})

    # Extract column names from headers
    column_names = [h.get("name", h.get("column", "")) for h in headers] if headers else []

    # Format data for display
    formatted_data = []
    if rows and headers:
        for row in rows[:200]:  # Limit to 200 rows
            row_dict = {}
            for i, col in enumerate(row):
                if i < len(headers):
                    row_dict[headers[i].get("name", f"col_{i}")] = col
                else:
                    row_dict[f"col_{i}"] = col
            formatted_data.append(row_dict)

    # Guess visualization type
    viz_type = _guess_visualization(rows, headers)

    # Calculate confidence based on narration source and data availability
    row_count = result.get("row_count", 0)
    narration_source = result.get("narration_source", "fallback")
    if row_count > 0 and narration_source == "llm":
        confidence = 0.9
    elif row_count > 0:
        confidence = 0.7
    else:
        confidence = 0.4

    # Generate answer/narration
    answer = result.get("narration") or ""
    if not answer and body.narrate:
        if row_count > 0:
            answer = f"Found {row_count} data points for your query."
        elif not result.get("success", True):
            answer = result.get("error") or "No data found for your query. Try adjusting the question or using the dropdown selectors."

    query_id = result.get("query_id", str(uuid.uuid4()))

    # Persist session context so multi-turn callers can retrieve it
    _sessions.set(session_id, {
        "org_id": user.org_id,
        "connection_id": body.connection_id,
        "last_query": body.query,
        "last_query_id": query_id,
        "last_dx_codes": result.get("dx_codes", []),
        "last_pe_codes": result.get("pe_codes", []),
        "row_count": row_count,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    })

    include_table = _user_wants_table(body.query)

    # Persist user question + assistant answer to chat_sessions table
    assistant_content = answer if answer else (f"Found {row_count} data points." if row_count > 0 else "No results found.")
    persist_err = await _persist_chat_turn(
        session_id=session_id,
        user_id=user.user_id,
        org_id=user.org_id,
        connection_id=body.connection_id,
        user_message=body.query,
        assistant_message=assistant_content,
        query_id=query_id,
        metadata={"row_count": row_count, "confidence": confidence},
    )
    if persist_err:
        logger.warning("Chat persistence failed for session %s: %s", session_id, persist_err)

    return Dhis2ChatQueryOut(
        success=True,
        answer=answer if body.narrate else None,
        data=formatted_data if (formatted_data and include_table) else None,
        data_column_names=column_names if (column_names and include_table) else None,
        sql_query=None,
        visualization_type=viz_type if include_table else None,
        execution_ms=execution_ms,
        confidence=confidence,
        show_confidence=False,
        session_id=session_id,
        query_id=query_id,
        error=None,
        row_count=row_count,
        persistence_error=persist_err,
    )


# ── Session Context Endpoint ───────────────────────────────────────────────


@router.get(
    "/chat/session/{session_id}",
    summary="Get session context for multi-turn chat",
)
async def get_session(
    session_id: str,
    user: OrgUser = Depends(_require_dhis2),
    _: None = Depends(_require_platform_db),
) -> Dict[str, Any]:
    """Return stored context for an existing session."""
    ctx = _sessions.get(session_id)
    if ctx is None or ctx.get("org_id") != user.org_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found or expired",
        )
    return {"session_id": session_id, "status": "active", **ctx}


# ── Health Check ───────────────────────────────────────────────────────────


@router.get(
    "/chat/health",
    summary="Check if chat service is available",
)
async def chat_health(
    user: OrgUser = Depends(_require_dhis2),
    _: None = Depends(_require_platform_db),
) -> Dict[str, Any]:
    """Check if DHIS2 chat service is available."""
    return {
        "status": "ok",
        "service": "dhis2_chat",
        "available": True,
    }