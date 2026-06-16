"""Multilingual content management."""

import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_super_admin
from app.core.audit_middleware import get_audit_context
from app.models.language_content import LanguageContent
from app.models.super_admin import SuperAdmin
from app.schemas.languages import (
    SUPPORTED_LANGUAGES,
    LanguageContentItem,
    LanguageContentResponse,
    LanguageContentUpsert,
    LanguageInfo,
)

router = APIRouter(prefix="/languages", tags=["languages"])


@router.get("", response_model=list[LanguageInfo])
async def list_languages(
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    result = []
    for code, name in SUPPORTED_LANGUAGES.items():
        count_row = await db.execute(
            select(func.count(LanguageContent.id))
            .where(LanguageContent.lang_code == code)
        )
        count = count_row.scalar() or 0

        last_row = await db.execute(
            select(LanguageContent.updated_at)
            .where(LanguageContent.lang_code == code)
            .order_by(LanguageContent.updated_at.desc())
            .limit(1)
        )
        last = last_row.scalar_one_or_none()
        result.append(LanguageInfo(code=code, name=name, string_count=count, last_updated=last))
    return result


@router.get("/{lang_code}/content", response_model=LanguageContentResponse)
async def get_language_content(
    lang_code: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    search: Optional[str] = Query(None),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    if lang_code not in SUPPORTED_LANGUAGES:
        raise HTTPException(status_code=400, detail=f"Unsupported language: {lang_code}. "
                            f"Supported: {list(SUPPORTED_LANGUAGES.keys())}")

    q = select(LanguageContent).where(LanguageContent.lang_code == lang_code)
    if search:
        q = q.where(
            (LanguageContent.string_key.ilike(f"%{search}%")) |
            (LanguageContent.value.ilike(f"%{search}%"))
        )

    total = (await db.execute(
        select(func.count(LanguageContent.id)).where(LanguageContent.lang_code == lang_code)
    )).scalar() or 0

    result = await db.execute(
        q.order_by(LanguageContent.string_key)
        .offset((page - 1) * page_size).limit(page_size)
    )
    items = result.scalars().all()

    return LanguageContentResponse(
        lang_code=lang_code,
        items=[LanguageContentItem.model_validate(i) for i in items],
        total=total,
    )


@router.put("/{lang_code}/content", response_model=LanguageContentResponse)
async def upsert_language_content(
    lang_code: str,
    body: LanguageContentUpsert,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    if lang_code not in SUPPORTED_LANGUAGES:
        raise HTTPException(status_code=400, detail=f"Unsupported language: {lang_code}")

    ctx = get_audit_context()
    now = datetime.now(timezone.utc)

    for key, value in body.strings.items():
        existing = (await db.execute(
            select(LanguageContent).where(
                LanguageContent.lang_code == lang_code,
                LanguageContent.string_key == key,
            )
        )).scalar_one_or_none()

        if existing:
            existing.value = value
            existing.updated_by_id = ctx.get("admin_id")
            existing.updated_at = now
        else:
            db.add(LanguageContent(
                lang_code=lang_code,
                string_key=key,
                value=value,
                updated_by_id=ctx.get("admin_id"),
            ))

    await db.commit()

    result = await db.execute(
        select(LanguageContent)
        .where(LanguageContent.lang_code == lang_code)
        .where(LanguageContent.string_key.in_(list(body.strings.keys())))
    )
    items = result.scalars().all()
    return LanguageContentResponse(
        lang_code=lang_code,
        items=[LanguageContentItem.model_validate(i) for i in items],
        total=len(items),
    )


@router.delete("/{lang_code}/content/{string_key}", status_code=204)
async def delete_language_string(
    lang_code: str,
    string_key: str,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(LanguageContent).where(
            LanguageContent.lang_code == lang_code,
            LanguageContent.string_key == string_key,
        )
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=404, detail="String not found")
    await db.delete(item)
    await db.commit()
