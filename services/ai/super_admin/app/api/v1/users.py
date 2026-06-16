"""Organization (health agency) management — super admin full CRUD."""

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession


def _ensure_tz(dt) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if hasattr(dt, "tzinfo") and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt

from app.api.deps import get_db, require_super_admin
from app.core.audit_middleware import write_audit_log
from app.models.super_admin import SuperAdmin
from app.schemas.common import PaginatedResponse
from app.schemas.users import (
    GeneratedApiKey,
    OrgActivity,
    OrgCreate,
    OrgDetail,
    OrgResponse,
    OrgUpdate,
)

router = APIRouter(prefix="/users", tags=["users"])

# These models live in the chatbot_platform DB which this service shares
from sqlalchemy import Column, String, Boolean, DateTime, Integer, text
from sqlalchemy.dialects.postgresql import UUID


async def _get_org_or_404(org_id: uuid.UUID, db: AsyncSession):
    result = await db.execute(
        text("SELECT * FROM organizations WHERE id = :id").bindparams(id=str(org_id))
    )
    row = result.mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Organization not found")
    return dict(row)


def _row_to_org_response(row: dict) -> OrgResponse:
    return OrgResponse(
        id=uuid.UUID(str(row["id"])),
        name=row["name"],
        slug=row["slug"],
        state_code=row.get("state_code") or "",
        contact_email=row.get("contact_email") or "",
        is_active=bool(row.get("is_active", True)),
        max_chatbots=int(row.get("max_chatbots") or 5),
        org_role=row.get("org_role") or "org_admin",
        created_at=_ensure_tz(row["created_at"]),
        updated_at=_ensure_tz(row.get("updated_at") or row["created_at"]),
    )


@router.get("", response_model=PaginatedResponse[OrgResponse])
async def list_organizations(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    state_code: str | None = Query(None),
    is_active: bool | None = Query(None),
    search: str | None = Query(None),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    conditions = []
    params: dict = {}
    if state_code:
        conditions.append("state_code = :state_code")
        params["state_code"] = state_code
    if is_active is not None:
        conditions.append("is_active = :is_active")
        params["is_active"] = is_active
    if search:
        conditions.append("(name ILIKE :search OR contact_email ILIKE :search)")
        params["search"] = f"%{search}%"

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    total_row = await db.execute(
        text(f"SELECT COUNT(*) FROM organizations {where}").bindparams(**params)
    )
    total = total_row.scalar() or 0

    params["limit"] = page_size
    params["offset"] = (page - 1) * page_size
    rows = await db.execute(
        text(f"SELECT * FROM organizations {where} ORDER BY created_at DESC "
             f"LIMIT :limit OFFSET :offset").bindparams(**params)
    )
    items = [_row_to_org_response(dict(r)) for r in rows.mappings().all()]
    pages = (total + page_size - 1) // page_size
    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size, pages=pages)


@router.get("/{org_id}", response_model=OrgDetail)
async def get_organization(
    org_id: uuid.UUID,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    row = await _get_org_or_404(org_id, db)
    base = _row_to_org_response(row)

    since_30d = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()

    chatbot_count_row = await db.execute(
        text("SELECT COUNT(*) FROM chatbots WHERE organization_id = :oid").bindparams(oid=str(org_id))
    )
    chatbot_count = chatbot_count_row.scalar() or 0

    active_chatbot_count_row = await db.execute(
        text("SELECT COUNT(*) FROM chatbots WHERE organization_id = :oid AND status = 'active'")
        .bindparams(oid=str(org_id))
    )
    active_chatbot_count = active_chatbot_count_row.scalar() or 0

    conv_count_row = await db.execute(
        text("SELECT COUNT(*) FROM conversations c JOIN chatbots b ON c.chatbot_id = b.id "
             "WHERE b.organization_id = :oid AND c.created_at >= :since")
        .bindparams(oid=str(org_id), since=since_30d)
    )
    conv_count = conv_count_row.scalar() or 0

    msg_count_row = await db.execute(
        text("SELECT COUNT(*) FROM messages m JOIN conversations c ON m.conversation_id = c.id "
             "JOIN chatbots b ON c.chatbot_id = b.id "
             "WHERE b.organization_id = :oid AND m.created_at >= :since")
        .bindparams(oid=str(org_id), since=since_30d)
    )
    msg_count = msg_count_row.scalar() or 0

    api_key_row = await db.execute(
        text("SELECT COUNT(*) FROM api_keys WHERE organization_id = :oid AND is_active = true")
        .bindparams(oid=str(org_id))
    )
    api_key_count = api_key_row.scalar() or 0

    return OrgDetail(
        **base.model_dump(),
        chatbot_count=chatbot_count,
        active_chatbot_count=active_chatbot_count,
        conversation_count_30d=conv_count,
        message_count_30d=msg_count,
        api_key_count=api_key_count,
    )


@router.post("", response_model=OrgResponse, status_code=201)
async def create_organization(
    body: OrgCreate,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    org_id = str(uuid.uuid4())
    slug = body.name.lower().replace(" ", "-")[:100]
    now = datetime.now(timezone.utc)
    await db.execute(
        text(
            "INSERT INTO organizations (id, name, slug, state_code, contact_email, "
            "max_chatbots, is_active, org_role, created_at, updated_at) "
            "VALUES (:id, :name, :slug, :state_code, :contact_email, "
            ":max_chatbots, true, 'org_admin', :now, :now)"
        ).bindparams(
            id=org_id, name=body.name, slug=slug, state_code=body.state_code,
            contact_email=body.contact_email, max_chatbots=body.max_chatbots, now=now,
        )
    )
    await db.commit()
    await write_audit_log(
        db, "CREATE_ORG", "organization", "POST", "/api/v1/admin/users",
        new_value={"name": body.name, "state_code": body.state_code},
    )
    row = await _get_org_or_404(uuid.UUID(org_id), db)
    return _row_to_org_response(row)


@router.patch("/{org_id}", response_model=OrgResponse)
async def update_organization(
    org_id: uuid.UUID,
    body: OrgUpdate,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    old_row = await _get_org_or_404(org_id, db)
    updates = body.model_dump(exclude_none=True)
    if not updates:
        return _row_to_org_response(old_row)

    set_clause = ", ".join(f"{k} = :{k}" for k in updates)
    updates["org_id"] = str(org_id)
    updates["now"] = datetime.now(timezone.utc)
    await db.execute(
        text(f"UPDATE organizations SET {set_clause}, updated_at = :now WHERE id = :org_id")
        .bindparams(**updates)
    )
    await db.commit()
    await write_audit_log(
        db, "UPDATE_ORG", "organization", "PATCH", f"/api/v1/admin/users/{org_id}",
        resource_id=str(org_id), old_value=dict(old_row), new_value=updates,
    )
    row = await _get_org_or_404(org_id, db)
    return _row_to_org_response(row)


@router.delete("/{org_id}", status_code=204)
async def deactivate_organization(
    org_id: uuid.UUID,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    await _get_org_or_404(org_id, db)
    await db.execute(
        text("UPDATE organizations SET is_active = false, updated_at = :now WHERE id = :org_id")
        .bindparams(org_id=str(org_id), now=datetime.now(timezone.utc))
    )
    await db.commit()
    await write_audit_log(
        db, "DEACTIVATE_ORG", "organization", "DELETE", f"/api/v1/admin/users/{org_id}",
        resource_id=str(org_id),
    )


@router.post("/{org_id}/activate", status_code=200)
async def activate_organization(
    org_id: uuid.UUID,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    await _get_org_or_404(org_id, db)
    await db.execute(
        text("UPDATE organizations SET is_active = true, updated_at = :now WHERE id = :org_id")
        .bindparams(org_id=str(org_id), now=datetime.now(timezone.utc))
    )
    await db.commit()
    return {"message": "Organization activated"}


@router.post("/{org_id}/reset-api-key", response_model=GeneratedApiKey)
async def reset_api_key(
    org_id: uuid.UUID,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    await _get_org_or_404(org_id, db)
    # Revoke all existing keys
    await db.execute(
        text("UPDATE api_keys SET is_active = false WHERE organization_id = :oid")
        .bindparams(oid=str(org_id))
    )
    raw_key = f"cp_{secrets.token_urlsafe(32)}"
    prefix = raw_key[:10]
    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
    key_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    await db.execute(
        text(
            "INSERT INTO api_keys (id, organization_id, key_hash, key_prefix, label, "
            "is_active, created_at) VALUES (:id, :org_id, :key_hash, :prefix, 'admin-reset', "
            "true, :now)"
        ).bindparams(id=key_id, org_id=str(org_id), key_hash=key_hash, prefix=prefix, now=now)
    )
    await db.commit()
    await write_audit_log(
        db, "RESET_API_KEY", "api_key", "POST",
        f"/api/v1/admin/users/{org_id}/reset-api-key",
        resource_id=str(org_id),
    )
    return GeneratedApiKey(raw_key=raw_key, prefix=prefix)


@router.get("/{org_id}/activity")
async def get_org_activity(
    org_id: uuid.UUID,
    days: int = Query(30, ge=1, le=365),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    await _get_org_or_404(org_id, db)
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    rows = await db.execute(
        text(
            "SELECT DATE(c.created_at) as date, COUNT(*) as conv_count, "
            "SUM(c.message_count) as msg_count, c.channel "
            "FROM conversations c JOIN chatbots b ON c.chatbot_id = b.id "
            "WHERE b.organization_id = :oid AND c.created_at >= :since "
            "GROUP BY DATE(c.created_at), c.channel "
            "ORDER BY date DESC"
        ).bindparams(oid=str(org_id), since=since)
    )
    data: dict = {}
    for row in rows.mappings().all():
        d = str(row["date"])
        if d not in data:
            data[d] = {"date": d, "conversation_count": 0, "message_count": 0, "channel_breakdown": {}}
        data[d]["conversation_count"] += int(row["conv_count"] or 0)
        data[d]["message_count"] += int(row["msg_count"] or 0)
        data[d]["channel_breakdown"][row["channel"] or "web"] = int(row["conv_count"] or 0)
    return list(data.values())
