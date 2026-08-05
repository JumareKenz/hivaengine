"""
PostgreSQL-backed conversation state manager.
Creates/retrieves conversations and persists messages.
"""

import uuid
from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation, Message, MessageRole
from app.services.validation_service import redact_pii


async def get_or_create_conversation(
    db: AsyncSession,
    chatbot_id: uuid.UUID,
    conversation_id: Optional[uuid.UUID] = None,
    external_user_id: Optional[str] = None,
    channel: str = "web",
) -> Conversation:
    """Get existing conversation or create a new one."""
    if conversation_id:
        result = await db.execute(
            select(Conversation)
            .where(Conversation.id == conversation_id, Conversation.chatbot_id == chatbot_id)
        )
        conv = result.scalar_one_or_none()
        if conv:
            return conv

    conv = Conversation(
        chatbot_id=chatbot_id,
        external_user_id=external_user_id,
        channel=channel,
    )
    db.add(conv)
    await db.flush()
    return conv


async def save_message(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    role: MessageRole,
    content: str,
    confidence_level: Optional[str] = None,
    confidence_score: Optional[float] = None,
    is_grounded: Optional[bool] = None,
    citations_json: Optional[dict] = None,
    retrieval_time_ms: Optional[int] = None,
    generation_time_ms: Optional[int] = None,
    prompt_tokens: Optional[int] = None,
    completion_tokens: Optional[int] = None,
) -> Message:
    """Save a message and increment conversation counter.

    `content` is redacted (email/phone/NIN-BVN/credit-card/IP patterns — see
    validation_service.redact_pii) before it's ever written to `messages.content`, which has no
    PHI protection of its own otherwise. This is the only place a Message row is constructed
    anywhere in this service (confirmed — the sole real call site), so this is the whole
    integration; nothing upstream needs to know redaction happens here. Deliberately redacts only
    at this storage boundary, not before: the caller's own RAG/LLM pipeline for the *current* turn
    already ran on the real `content` before calling this — only what gets persisted (and therefore
    only what a later `get_recent_messages()` history read sees) is the redacted version."""
    msg = Message(
        conversation_id=conversation_id,
        role=role,
        content=redact_pii(content),
        confidence_level=confidence_level,
        confidence_score=confidence_score,
        is_grounded=is_grounded,
        citations_json=citations_json,
        retrieval_time_ms=retrieval_time_ms,
        generation_time_ms=generation_time_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )
    db.add(msg)

    # Increment message count
    await db.execute(
        update(Conversation)
        .where(Conversation.id == conversation_id)
        .values(
            message_count=Conversation.message_count + 1,
            updated_at=datetime.now(timezone.utc),
        )
    )

    await db.flush()
    return msg


async def get_recent_messages(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    limit: int = 6,
) -> List[dict]:
    """
    Return the last `limit` messages from a conversation in chronological order.
    Used to inject conversation history into the RAG pipeline for context continuity.
    """
    result = await db.execute(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.desc())
        .limit(limit)
    )
    msgs = list(reversed(result.scalars().all()))
    return [{"role": m.role.value, "content": m.content} for m in msgs]
