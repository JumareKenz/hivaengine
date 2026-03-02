"""Analytics endpoints (Org Admin)."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, get_current_org
from app.models.chatbot import Chatbot
from app.models.organization import Organization
from app.services.analytics_service import (
    get_chatbot_summary,
    get_knowledge_gaps,
    get_topic_clusters,
)

router = APIRouter(prefix="/analytics", tags=["analytics"])


async def _verify_chatbot_access(chatbot_id: uuid.UUID, org: Organization, db: AsyncSession):
    result = await db.execute(
        select(Chatbot).where(Chatbot.id == chatbot_id, Chatbot.organization_id == org.id)
    )
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="Chatbot not found")


@router.get("/chatbots/{chatbot_id}/summary")
async def chatbot_summary(
    chatbot_id: uuid.UUID,
    days: int = Query(30, ge=1, le=365),
    org: Organization = Depends(get_current_org),
    db: AsyncSession = Depends(get_db),
):
    await _verify_chatbot_access(chatbot_id, org, db)
    return await get_chatbot_summary(db, chatbot_id, days)


@router.get("/chatbots/{chatbot_id}/topics")
async def chatbot_topics(
    chatbot_id: uuid.UUID,
    days: int = Query(30, ge=1, le=365),
    org: Organization = Depends(get_current_org),
    db: AsyncSession = Depends(get_db),
):
    await _verify_chatbot_access(chatbot_id, org, db)
    return await get_topic_clusters(db, chatbot_id, days)


@router.get("/chatbots/{chatbot_id}/gaps")
async def chatbot_gaps(
    chatbot_id: uuid.UUID,
    days: int = Query(30, ge=1, le=365),
    limit: int = Query(20, ge=1, le=100),
    org: Organization = Depends(get_current_org),
    db: AsyncSession = Depends(get_db),
):
    await _verify_chatbot_access(chatbot_id, org, db)
    return await get_knowledge_gaps(db, chatbot_id, days, limit)
