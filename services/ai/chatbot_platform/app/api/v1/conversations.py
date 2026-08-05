"""Conversation viewing and rating endpoints (Org Admin)."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import get_db, get_current_org
from app.models.chatbot import Chatbot
from app.models.conversation import Conversation, Message
from app.models.organization import Organization
from app.schemas.common import PaginatedResponse
from app.schemas.conversation import (
    ConversationDetailResponse,
    ConversationResponse,
    RatingRequest,
)

router = APIRouter(prefix="/chatbots/{chatbot_id}/conversations", tags=["conversations"])


async def _get_org_chatbot(chatbot_id: uuid.UUID, org: Organization, db: AsyncSession) -> Chatbot:
    result = await db.execute(
        select(Chatbot).where(Chatbot.id == chatbot_id, Chatbot.organization_id == org.id)
    )
    chatbot = result.scalar_one_or_none()
    if not chatbot:
        raise HTTPException(status_code=404, detail="Chatbot not found")
    return chatbot


@router.get("", response_model=PaginatedResponse[ConversationResponse])
async def list_conversations(
    chatbot_id: uuid.UUID,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    org: Organization = Depends(get_current_org),
    db: AsyncSession = Depends(get_db),
):
    await _get_org_chatbot(chatbot_id, org, db)

    total = (await db.execute(
        select(func.count(Conversation.id)).where(Conversation.chatbot_id == chatbot_id)
    )).scalar()

    result = await db.execute(
        select(Conversation)
        .where(Conversation.chatbot_id == chatbot_id)
        .order_by(Conversation.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )

    return PaginatedResponse(
        items=result.scalars().all(),
        total=total,
        page=page,
        page_size=page_size,
        pages=(total + page_size - 1) // page_size,
    )


@router.get("/{conv_id}", response_model=ConversationDetailResponse)
async def get_conversation(
    chatbot_id: uuid.UUID,
    conv_id: uuid.UUID,
    org: Organization = Depends(get_current_org),
    db: AsyncSession = Depends(get_db),
):
    await _get_org_chatbot(chatbot_id, org, db)

    result = await db.execute(
        select(Conversation)
        .options(selectinload(Conversation.messages))
        .where(Conversation.id == conv_id, Conversation.chatbot_id == chatbot_id)
    )
    conv = result.scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conv


@router.post("/{conv_id}/rate", status_code=200)
async def rate_conversation(
    chatbot_id: uuid.UUID,
    conv_id: uuid.UUID,
    data: RatingRequest,
    org: Organization = Depends(get_current_org),
    db: AsyncSession = Depends(get_db),
):
    await _get_org_chatbot(chatbot_id, org, db)

    result = await db.execute(
        select(Conversation)
        .where(Conversation.id == conv_id, Conversation.chatbot_id == chatbot_id)
    )
    conv = result.scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    conv.satisfaction_rating = data.rating
    await db.commit()
    return {"status": "ok", "rating": data.rating}


@router.delete("/erase", status_code=200)
async def erase_user_conversations(
    chatbot_id: uuid.UUID,
    external_user_id: str = Query(..., min_length=1),
    org: Organization = Depends(get_current_org),
    db: AsyncSession = Depends(get_db),
):
    """GDPR Art. 17 / NDPA right-to-erasure for one end-user's chat history under this chatbot.

    Messages cascade at the DB level (FK ondelete=CASCADE on messages.conversation_id) — deleting
    the conversations is the whole operation."""
    await _get_org_chatbot(chatbot_id, org, db)

    result = await db.execute(
        delete(Conversation).where(
            Conversation.chatbot_id == chatbot_id,
            Conversation.external_user_id == external_user_id,
        )
    )
    await db.commit()
    return {"status": "ok", "conversations_deleted": result.rowcount}
