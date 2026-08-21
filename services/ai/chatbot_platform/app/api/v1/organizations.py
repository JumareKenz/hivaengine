"""Organization management endpoints (Platform Admin only)."""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_platform_admin
from app.core.security import generate_api_key, hash_api_key
from app.models.chatbot import Chatbot
from app.models.organization import ApiKey, Organization
from app.schemas.common import PaginatedResponse
from app.schemas.organization import (
    ApiKeyCreate,
    ApiKeyCreatedResponse,
    ApiKeyResponse,
    OrganizationCreate,
    OrganizationResponse,
    OrganizationUpdate,
)
from app.services.slug_generator import generate_unique_slug

router = APIRouter(prefix="/organizations", tags=["organizations"])


@router.post("", response_model=OrganizationResponse, status_code=201)
async def create_organization(
    data: OrganizationCreate,
    _: bool = Depends(require_platform_admin),
    db: AsyncSession = Depends(get_db),
):
    slug = await generate_unique_slug(db, Organization, data.name)
    org = Organization(
        name=data.name,
        slug=slug,
        state_code=data.state_code,
        contact_email=data.contact_email,
        max_chatbots=data.max_chatbots,
        plan_id=data.plan_id,
    )
    db.add(org)
    await db.commit()
    await db.refresh(org)
    return org


@router.get("", response_model=PaginatedResponse[OrganizationResponse])
async def list_organizations(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    _: bool = Depends(require_platform_admin),
    db: AsyncSession = Depends(get_db),
):
    total_result = await db.execute(select(func.count(Organization.id)))
    total = total_result.scalar()

    result = await db.execute(
        select(Organization)
        .order_by(Organization.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    orgs = result.scalars().all()

    return PaginatedResponse(
        items=orgs,
        total=total,
        page=page,
        page_size=page_size,
        pages=(total + page_size - 1) // page_size,
    )


@router.get("/{org_id}", response_model=OrganizationResponse)
async def get_organization(
    org_id: uuid.UUID,
    _: bool = Depends(require_platform_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(Organization).where(Organization.id == org_id))
    org = result.scalar_one_or_none()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")
    return org


@router.patch("/{org_id}", response_model=OrganizationResponse)
async def update_organization(
    org_id: uuid.UUID,
    data: OrganizationUpdate,
    _: bool = Depends(require_platform_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(Organization).where(Organization.id == org_id))
    org = result.scalar_one_or_none()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")

    update_data = data.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(org, key, value)

    await db.commit()
    await db.refresh(org)
    return org


@router.delete("/{org_id}", status_code=204)
async def deactivate_organization(
    org_id: uuid.UUID,
    _: bool = Depends(require_platform_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(Organization).where(Organization.id == org_id))
    org = result.scalar_one_or_none()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")

    org.is_active = False
    await db.commit()


# --- API Key management ---

@router.post("/{org_id}/api-keys", response_model=ApiKeyCreatedResponse, status_code=201)
async def create_api_key(
    org_id: uuid.UUID,
    data: ApiKeyCreate,
    _: bool = Depends(require_platform_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(Organization).where(Organization.id == org_id))
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="Organization not found")

    if data.chatbot_id is not None:
        chatbot_result = await db.execute(
            select(Chatbot).where(Chatbot.id == data.chatbot_id, Chatbot.organization_id == org_id)
        )
        if not chatbot_result.scalar_one_or_none():
            raise HTTPException(
                status_code=404,
                detail=f"Chatbot {data.chatbot_id} not found in this organization",
            )

    raw_key, prefix = generate_api_key()
    expires_at = None
    if data.expires_in_days:
        expires_at = datetime.now(timezone.utc) + timedelta(days=data.expires_in_days)

    api_key = ApiKey(
        organization_id=org_id,
        key_hash=hash_api_key(raw_key),
        key_prefix=prefix,
        label=data.label,
        scope=data.scope,
        chatbot_id=data.chatbot_id,
        expires_at=expires_at,
    )
    db.add(api_key)
    await db.commit()
    await db.refresh(api_key)

    return ApiKeyCreatedResponse(
        id=api_key.id,
        key_prefix=api_key.key_prefix,
        label=api_key.label,
        is_active=api_key.is_active,
        scope=api_key.scope,
        chatbot_id=api_key.chatbot_id,
        expires_at=api_key.expires_at,
        last_used_at=api_key.last_used_at,
        created_at=api_key.created_at,
        raw_key=raw_key,
    )


@router.get("/{org_id}/api-keys", response_model=list[ApiKeyResponse])
async def list_api_keys(
    org_id: uuid.UUID,
    _: bool = Depends(require_platform_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(ApiKey)
        .where(ApiKey.organization_id == org_id)
        .order_by(ApiKey.created_at.desc())
    )
    return result.scalars().all()


@router.delete("/{org_id}/api-keys/{key_id}", status_code=204)
async def revoke_api_key(
    org_id: uuid.UUID,
    key_id: uuid.UUID,
    _: bool = Depends(require_platform_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(ApiKey).where(ApiKey.id == key_id, ApiKey.organization_id == org_id)
    )
    key = result.scalar_one_or_none()
    if not key:
        raise HTTPException(status_code=404, detail="API key not found")

    key.is_active = False
    await db.commit()
