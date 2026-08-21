"""
DHIS2 Chat Session Persistence API

POST   /api/v1/portal/chat/sessions          - Create new chat session
GET    /api/v1/portal/chat/sessions          - List user's chat sessions (paginated)
GET    /api/v1/portal/chat/sessions/:id      - Get specific session with full messages
PATCH  /api/v1/portal/chat/sessions/:id      - Append message or update title
DELETE /api/v1/portal/chat/sessions/:id      - Delete session

Auth: require_org_member (org_viewer, org_admin, or platform_admin).
Session ownership is verified before any read/write operation.
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.api.v1.agency.auth import OrgUser, require_org_member_scoped
from app.core.platform_db import get_platform_db, is_platform_db_available

_require_dhis2 = require_org_member_scoped("dhis2")

logger = logging.getLogger("hiva.portal.chat_sessions")

router = APIRouter()


# ── Helpers ──────────────────────────────────────────────────────────────────


def _require_platform_db():
    if not is_platform_db_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Platform database unavailable",
        )


def _generate_title_from_first_message(messages: List[Dict[str, Any]]) -> str:
    """
    Generate a chat title from the first user message.
    Takes first 60 characters, strips markdown, and trims.
    """
    if not messages:
        return "New Chat"

    # Find first user message
    first_user_msg = None
    for msg in messages:
        if msg.get("role") == "user":
            first_user_msg = msg.get("content", "")
            break

    if not first_user_msg:
        return "New Chat"

    # Strip markdown syntax (basic removal: *, #, [], etc.)
    text = re.sub(r'[*_#\[\]`]', '', first_user_msg)
    text = text.strip()

    # Take first 60 characters
    if len(text) > 60:
        text = text[:60].rsplit(' ', 1)[0] + '...'

    return text if text else "New Chat"


# ── Models ───────────────────────────────────────────────────────────────────


class ChatMessage(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    role: str = Field(..., description="user | assistant")
    content: str
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    metadata: Optional[Dict[str, Any]] = None


class ChatSessionCreateIn(BaseModel):
    connection_id: Optional[str] = Field(None, description="DHIS2 connection ID")
    dhis2_context_snapshot: Optional[Dict[str, Any]] = Field(
        None,
        description="Snapshot of selected org units, periods, indicators at session creation"
    )


class ChatSessionCreateOut(BaseModel):
    session: Dict[str, Any]


class ChatSessionListItem(BaseModel):
    id: str
    title: str
    connection_id: Optional[str] = None
    created_at: str
    updated_at: str
    message_count: int


class ChatSessionListOut(BaseModel):
    sessions: List[ChatSessionListItem]
    total: int
    offset: int
    limit: int


class ChatSessionDetailOut(BaseModel):
    session: Dict[str, Any]


class ChatSessionPatchIn(BaseModel):
    message: Optional[ChatMessage] = Field(None, description="Message to append")
    title: Optional[str] = Field(None, description="New title")


class ChatSessionPatchOut(BaseModel):
    session: Dict[str, Any]


class ChatSessionDeleteOut(BaseModel):
    deleted: bool


# ── Endpoint 1: Create Session ──────────────────────────────────────────────


@router.post(
    "/chat/sessions",
    response_model=ChatSessionCreateOut,
    summary="Create a new chat session",
)
async def create_session(
    body: ChatSessionCreateIn,
    user: OrgUser = Depends(_require_dhis2),
    _: None = Depends(_require_platform_db),
) -> ChatSessionCreateOut:
    """
    Create a new chat session for the authenticated user.

    Returns the session ID and creation timestamp.
    """
    if not body.connection_id:
        logger.warning(f"Session created without connection_id for user {user.user_id}")

    pool = get_platform_db()
    session_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)

    async with pool.acquire() as db:
        await db.execute(
            """
            INSERT INTO chat_sessions
                (id, user_id, org_id, connection_id, title, messages, dhis2_context_snapshot, created_at, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $8)
            """,
            session_id,
            user.user_id,
            user.org_id,
            body.connection_id,
            "New Chat",
            "[]",
            body.dhis2_context_snapshot if body.dhis2_context_snapshot else None,
            now,
        )

    return ChatSessionCreateOut(
        session={
            "id": session_id,
            "title": "New Chat",
            "created_at": now.isoformat(),
            "updated_at": now.isoformat(),
        }
    )


# ── Endpoint 2: List Sessions ───────────────────────────────────────────────


@router.get(
    "/chat/sessions",
    response_model=ChatSessionListOut,
    summary="List user's chat sessions",
)
async def list_sessions(
    user: OrgUser = Depends(_require_dhis2),
    _: None = Depends(_require_platform_db),
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
) -> ChatSessionListOut:
    """
    List all chat sessions for the authenticated user, ordered by most recently updated.

    Returns session metadata with message count (full messages not included in list view).
    """
    logger.info(f"Listing sessions for user {user.user_id}, offset={offset}, limit={limit}")
    pool = get_platform_db()

    async with pool.acquire() as db:
        rows = await db.fetch(
            """
            SELECT
                id,
                title,
                connection_id,
                created_at,
                updated_at,
                jsonb_array_length(messages) as message_count
            FROM chat_sessions
            WHERE user_id = $1
            ORDER BY updated_at DESC
            LIMIT $2 OFFSET $3
            """,
            user.user_id,
            limit,
            offset,
        )

        total = await db.fetchval(
            "SELECT COUNT(*) FROM chat_sessions WHERE user_id = $1",
            user.user_id,
        )

    sessions = [
        ChatSessionListItem(
            id=row["id"],
            title=row["title"],
            connection_id=row["connection_id"],
            created_at=row["created_at"].isoformat(),
            updated_at=row["updated_at"].isoformat(),
            message_count=row["message_count"] or 0,
        )
        for row in rows
    ]

    return ChatSessionListOut(
        sessions=sessions,
        total=total or 0,
        offset=offset,
        limit=limit,
    )


# ── Endpoint 3: Get Session Detail ──────────────────────────────────────────


@router.get(
    "/chat/sessions/{session_id}",
    response_model=ChatSessionDetailOut,
    summary="Get session with full message history",
)
async def get_session(
    session_id: str,
    user: OrgUser = Depends(_require_dhis2),
    _: None = Depends(_require_platform_db),
) -> ChatSessionDetailOut:
    """
    Get a specific chat session with full message history.

    Returns 403 if the session belongs to a different user.
    """
    pool = get_platform_db()

    async with pool.acquire() as db:
        row = await db.fetchrow(
            """
            SELECT id, title, connection_id, messages, dhis2_context_snapshot, created_at, updated_at
            FROM chat_sessions
            WHERE id = $1
            """,
            session_id,
        )

    if not row:
        logger.warning(f"Session {session_id} not found")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found",
        )

    # Verify ownership (user_id is not in SELECT but we check via a second query for security)
    async with pool.acquire() as db:
        owner_id = await db.fetchval(
            "SELECT user_id FROM chat_sessions WHERE id = $1",
            session_id,
        )

    if owner_id != user.user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Session does not belong to your user account",
        )

    # asyncpg may return JSONB as a parsed list or as a raw JSON string
    import json as _json
    messages = row["messages"] if row["messages"] is not None else []
    if isinstance(messages, str):
        try:
            messages = _json.loads(messages)
        except (ValueError, TypeError):
            logger.error(f"Session {session_id} has unparseable messages string")
            messages = []
    if not isinstance(messages, list):
        logger.error(f"Session {session_id} has invalid messages type: {type(messages)}")
        messages = []

    logger.info(f"Retrieved session {session_id}: {len(messages)} messages")

    return ChatSessionDetailOut(
        session={
            "id": row["id"],
            "title": row["title"],
            "connection_id": row["connection_id"],  # Include connection_id in response
            "messages": messages,
            "dhis2_context_snapshot": row["dhis2_context_snapshot"] if row["dhis2_context_snapshot"] else {},
            "created_at": row["created_at"].isoformat(),
            "updated_at": row["updated_at"].isoformat(),
        }
    )


# ── Endpoint 4: Update Session (Append Message or Change Title) ─────────────


@router.patch(
    "/chat/sessions/{session_id}",
    response_model=ChatSessionPatchOut,
    summary="Append message or update title",
)
async def update_session(
    session_id: str,
    body: ChatSessionPatchIn,
    user: OrgUser = Depends(_require_dhis2),
    _: None = Depends(_require_platform_db),
) -> ChatSessionPatchOut:
    """
    Update a chat session by appending a message and/or changing the title.

    - If `message` is provided: appends it to the messages array
    - If the title is still "New Chat" and this is the first user message: auto-generates title
    - If `title` is provided: updates the title field
    - Updates `updated_at` to NOW() on every PATCH

    Returns 403 if the session belongs to a different user.
    """
    pool = get_platform_db()

    # Verify ownership
    async with pool.acquire() as db:
        row = await db.fetchrow(
            "SELECT user_id, title, messages FROM chat_sessions WHERE id = $1",
            session_id,
        )

    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found",
        )

    if row["user_id"] != user.user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Session does not belong to your user account",
        )

    now = datetime.now(timezone.utc)

    # Build update logic
    if body.message:
        # Append message to JSONB array
        import json
        message_dict = body.message.dict()

        try:
            async with pool.acquire() as db:
                await db.execute(
                    """
                    UPDATE chat_sessions
                    SET messages = messages || $1::jsonb,
                        updated_at = $2
                    WHERE id = $3
                    """,
                    json.dumps([message_dict]),  # asyncpg expects JSON string for JSONB
                    now,
                    session_id,
                )
        except Exception as e:
            logger.error(f"Failed to append message to session {session_id}: {e}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to save message: {str(e)}",
            )

        # Auto-generate title if still "New Chat" and this is the first user message
        current_title = row["title"]
        current_messages = row["messages"] or []  # Handle None case

        if current_title == "New Chat" and body.message.role == "user":
            # Check if there are any prior user messages
            has_prior_user_msg = any(
                msg.get("role") == "user" for msg in current_messages if isinstance(msg, dict)
            )

            if not has_prior_user_msg:
                # This is the first user message — generate title
                new_title = _generate_title_from_first_message([message_dict])
                async with pool.acquire() as db:
                    await db.execute(
                        "UPDATE chat_sessions SET title = $1 WHERE id = $2",
                        new_title,
                        session_id,
                    )

    if body.title:
        # Explicit title update
        async with pool.acquire() as db:
            await db.execute(
                """
                UPDATE chat_sessions
                SET title = $1, updated_at = $2
                WHERE id = $3
                """,
                body.title,
                now,
                session_id,
            )

    # Fetch updated session
    async with pool.acquire() as db:
        updated_row = await db.fetchrow(
            "SELECT id, title, updated_at FROM chat_sessions WHERE id = $1",
            session_id,
        )

    return ChatSessionPatchOut(
        session={
            "id": updated_row["id"],
            "title": updated_row["title"],
            "updated_at": updated_row["updated_at"].isoformat(),
        }
    )


# ── Endpoint 5: Delete Session ──────────────────────────────────────────────


@router.delete(
    "/chat/sessions/{session_id}",
    response_model=ChatSessionDeleteOut,
    summary="Delete a chat session",
)
async def delete_session(
    session_id: str,
    user: OrgUser = Depends(_require_dhis2),
    _: None = Depends(_require_platform_db),
) -> ChatSessionDeleteOut:
    """
    Hard delete a chat session and all its messages.

    Returns 403 if the session belongs to a different user.
    """
    pool = get_platform_db()

    # Verify ownership
    async with pool.acquire() as db:
        owner_id = await db.fetchval(
            "SELECT user_id FROM chat_sessions WHERE id = $1",
            session_id,
        )

    if not owner_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found",
        )

    if owner_id != user.user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Session does not belong to your user account",
        )

    # Delete session
    async with pool.acquire() as db:
        await db.execute(
            "DELETE FROM chat_sessions WHERE id = $1",
            session_id,
        )

    return ChatSessionDeleteOut(deleted=True)
