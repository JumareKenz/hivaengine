"""Platform-wide settings management."""

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_super_admin
from app.core.audit_middleware import get_audit_context, write_audit_log
from app.models.platform_setting import PlatformSetting
from app.models.super_admin import SuperAdmin
from app.schemas.settings import SettingResponse, SettingUpsert, SettingsListResponse

router = APIRouter(prefix="/settings", tags=["settings"])

DEFAULT_SETTINGS = [
    ("llm.rag_model", "google/gemini-3.1-flash-lite-preview", "string", "LLM model for RAG queries"),
    ("llm.admin_model", "Qwen/Qwen2.5-7B-Instruct", "string", "LLM model for NL-to-SQL"),
    ("llm.triage_model", "google/gemini-3.1-flash-lite-preview", "string", "LLM model for clinical triage"),
    ("llm.voice_model", "openai/whisper-large-v3-turbo", "string", "STT model for voice service"),
    ("rag.min_confidence", "0.5", "number", "Minimum RAG confidence threshold (0.0-1.0)"),
    ("rag.top_k", "7", "number", "Number of retrieved chunks for RAG"),
    ("platform.maintenance_mode", "false", "boolean", "Enable platform maintenance mode"),
    ("platform.whatsapp_enabled", "true", "boolean", "Global WhatsApp integration toggle"),
    ("platform.voice_enabled", "true", "boolean", "Global voice service toggle"),
    ("platform.max_message_length", "2000", "number", "Max user message length in characters"),
    ("billing.estimated_cost_per_hiu", "0.02", "number",
     "Estimated infra cost (USD) per HIU consumed, used only for the admin dashboard's margin "
     "estimate — no real per-call cost ledger exists yet, so this is an editable assumption."),
]


@router.get("", response_model=SettingsListResponse)
async def list_settings(
    search: str | None = Query(None),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    q = select(PlatformSetting)
    if search:
        q = q.where(PlatformSetting.key.ilike(f"%{search}%"))

    result = await db.execute(q.order_by(PlatformSetting.key))
    items = result.scalars().all()
    return SettingsListResponse(
        settings=[SettingResponse.model_validate(s) for s in items],
        total=len(items),
    )


@router.get("/{key:path}", response_model=SettingResponse)
async def get_setting(
    key: str,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(PlatformSetting).where(PlatformSetting.key == key))
    setting = result.scalar_one_or_none()
    if not setting:
        raise HTTPException(status_code=404, detail=f"Setting '{key}' not found")
    return SettingResponse.model_validate(setting)


@router.put("/{key:path}", response_model=SettingResponse)
async def upsert_setting(
    key: str,
    body: SettingUpsert,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    ctx = get_audit_context()
    value_str = _serialize_value(body.value, body.value_type)

    result = await db.execute(select(PlatformSetting).where(PlatformSetting.key == key))
    setting = result.scalar_one_or_none()

    old_value = {"key": key, "value": setting.value if setting else None}

    if setting:
        setting.value = value_str
        setting.value_type = body.value_type
        if body.description is not None:
            setting.description = body.description
        setting.updated_by_id = ctx.get("admin_id")
        setting.updated_by_email = ctx.get("email")
        setting.updated_at = datetime.now(timezone.utc)
    else:
        setting = PlatformSetting(
            key=key,
            value=value_str,
            value_type=body.value_type,
            description=body.description,
            updated_by_id=ctx.get("admin_id"),
            updated_by_email=ctx.get("email"),
        )
        db.add(setting)

    await db.commit()
    await db.refresh(setting)
    await write_audit_log(
        db, "UPDATE_PLATFORM_SETTING", "platform_setting", "PUT",
        f"/api/v1/admin/settings/{key}",
        resource_id=key, old_value=old_value, new_value={"key": key, "value": value_str},
    )
    return SettingResponse.model_validate(setting)


def _serialize_value(value, value_type: str) -> str:
    if value_type == "json":
        return json.dumps(value)
    if value_type == "boolean":
        return "true" if value else "false"
    return str(value)


async def seed_default_settings(db: AsyncSession) -> None:
    """Insert default settings if they don't already exist."""
    for key, value, vtype, desc in DEFAULT_SETTINGS:
        existing = (await db.execute(
            select(PlatformSetting).where(PlatformSetting.key == key)
        )).scalar_one_or_none()
        if not existing:
            db.add(PlatformSetting(key=key, value=value, value_type=vtype, description=desc))
    await db.commit()
