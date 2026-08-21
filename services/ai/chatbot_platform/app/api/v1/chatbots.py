"""Chatbot CRUD and lifecycle management endpoints (Org Admin)."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_scoped_org
from app.models.chatbot import Chatbot, ChatbotStatus
from app.models.organization import Organization
from app.schemas.chatbot import ChatbotCreate, ChatbotResponse, ChatbotUpdate
from app.schemas.common import PaginatedResponse
from app.services.slug_generator import generate_unique_slug

router = APIRouter(prefix="/chatbots", tags=["chatbots"])

# A "chatbots"-scoped key (optionally further restricted to one chatbot_id) authorizes the
# per-chatbot routes below (get/update/delete/activate/pause/archive). The two collection-level
# routes (create, list) use the stricter collection_level variant instead — a chatbot_id-
# restricted key is always rejected there (see require_scoped_org's docstring).
_require_chatbots_scope = require_scoped_org("chatbots")
_require_chatbots_collection_scope = require_scoped_org("chatbots", collection_level=True)

VALID_TRANSITIONS = {
    ChatbotStatus.DRAFT: {ChatbotStatus.ACTIVE, ChatbotStatus.ARCHIVED},
    ChatbotStatus.ACTIVE: {ChatbotStatus.PAUSED, ChatbotStatus.ARCHIVED},
    ChatbotStatus.PAUSED: {ChatbotStatus.ACTIVE, ChatbotStatus.ARCHIVED},
    ChatbotStatus.ARCHIVED: set(),
}


@router.post("", response_model=ChatbotResponse, status_code=201)
async def create_chatbot(
    data: ChatbotCreate,
    org: Organization = Depends(_require_chatbots_collection_scope),
    db: AsyncSession = Depends(get_db),
):
    # Check chatbot quota
    count_result = await db.execute(
        select(func.count(Chatbot.id))
        .where(Chatbot.organization_id == org.id, Chatbot.status != ChatbotStatus.ARCHIVED)
    )
    count = count_result.scalar()
    if count >= org.max_chatbots:
        raise HTTPException(status_code=429, detail=f"Chatbot quota reached ({org.max_chatbots})")

    slug = await generate_unique_slug(db, Chatbot, data.name)
    chatbot = Chatbot(
        organization_id=org.id,
        name=data.name,
        slug=slug,
        system_prompt=data.system_prompt,
        welcome_message=data.welcome_message,
        fallback_message=data.fallback_message,
        brand_color=data.brand_color,
        temperature=data.temperature,
        top_k=data.top_k,
        min_confidence=data.min_confidence,
        enable_citations=data.enable_citations,
        enable_grounding=data.enable_grounding,
        strict_domain=data.strict_domain,
        domain_keywords={"keywords": data.domain_keywords} if data.domain_keywords else None,
        agent_mode=data.agent_mode,
    )
    db.add(chatbot)
    await db.commit()
    await db.refresh(chatbot)
    return chatbot


@router.get("", response_model=PaginatedResponse[ChatbotResponse])
async def list_chatbots(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: ChatbotStatus | None = None,
    org: Organization = Depends(_require_chatbots_collection_scope),
    db: AsyncSession = Depends(get_db),
):
    query = select(Chatbot).where(Chatbot.organization_id == org.id)
    count_query = select(func.count(Chatbot.id)).where(Chatbot.organization_id == org.id)

    if status:
        query = query.where(Chatbot.status == status)
        count_query = count_query.where(Chatbot.status == status)

    total = (await db.execute(count_query)).scalar()
    result = await db.execute(
        query.order_by(Chatbot.created_at.desc())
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


async def _get_org_chatbot(
    chatbot_id: uuid.UUID, org: Organization, db: AsyncSession
) -> Chatbot:
    result = await db.execute(
        select(Chatbot).where(Chatbot.id == chatbot_id, Chatbot.organization_id == org.id)
    )
    chatbot = result.scalar_one_or_none()
    if not chatbot:
        raise HTTPException(status_code=404, detail="Chatbot not found")
    return chatbot


@router.get("/{chatbot_id}", response_model=ChatbotResponse)
async def get_chatbot(
    chatbot_id: uuid.UUID,
    org: Organization = Depends(_require_chatbots_scope),
    db: AsyncSession = Depends(get_db),
):
    return await _get_org_chatbot(chatbot_id, org, db)


@router.patch("/{chatbot_id}", response_model=ChatbotResponse)
async def update_chatbot(
    chatbot_id: uuid.UUID,
    data: ChatbotUpdate,
    org: Organization = Depends(_require_chatbots_scope),
    db: AsyncSession = Depends(get_db),
):
    chatbot = await _get_org_chatbot(chatbot_id, org, db)
    update_data = data.model_dump(exclude_unset=True)

    if "domain_keywords" in update_data and update_data["domain_keywords"] is not None:
        update_data["domain_keywords"] = {"keywords": update_data["domain_keywords"]}

    for key, value in update_data.items():
        setattr(chatbot, key, value)

    await db.commit()
    await db.refresh(chatbot)
    return chatbot


@router.delete("/{chatbot_id}", status_code=204)
async def delete_chatbot(
    chatbot_id: uuid.UUID,
    org: Organization = Depends(_require_chatbots_scope),
    db: AsyncSession = Depends(get_db),
):
    chatbot = await _get_org_chatbot(chatbot_id, org, db)
    chatbot.status = ChatbotStatus.ARCHIVED
    await db.commit()


@router.post("/{chatbot_id}/activate", response_model=ChatbotResponse)
async def activate_chatbot(
    chatbot_id: uuid.UUID,
    org: Organization = Depends(_require_chatbots_scope),
    db: AsyncSession = Depends(get_db),
):
    return await _transition(chatbot_id, ChatbotStatus.ACTIVE, org, db)


@router.post("/{chatbot_id}/pause", response_model=ChatbotResponse)
async def pause_chatbot(
    chatbot_id: uuid.UUID,
    org: Organization = Depends(_require_chatbots_scope),
    db: AsyncSession = Depends(get_db),
):
    return await _transition(chatbot_id, ChatbotStatus.PAUSED, org, db)


@router.post("/{chatbot_id}/archive", response_model=ChatbotResponse)
async def archive_chatbot(
    chatbot_id: uuid.UUID,
    org: Organization = Depends(_require_chatbots_scope),
    db: AsyncSession = Depends(get_db),
):
    return await _transition(chatbot_id, ChatbotStatus.ARCHIVED, org, db)


async def _transition(
    chatbot_id: uuid.UUID,
    target: ChatbotStatus,
    org: Organization,
    db: AsyncSession,
) -> Chatbot:
    chatbot = await _get_org_chatbot(chatbot_id, org, db)
    allowed = VALID_TRANSITIONS.get(chatbot.status, set())
    if target not in allowed:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot transition from {chatbot.status.value} to {target.value}",
        )
    chatbot.status = target
    await db.commit()
    await db.refresh(chatbot)
    return chatbot
