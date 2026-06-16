"""System health alerts CRUD."""

import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_super_admin
from app.core.audit_middleware import get_audit_context
from app.models.super_admin import SuperAdmin
from app.models.system_alert import SystemAlert
from app.schemas.alerts import AlertCreate, AlertResolveRequest, AlertResponse
from app.schemas.common import PaginatedResponse

router = APIRouter(prefix="/alerts", tags=["alerts"])


@router.get("", response_model=PaginatedResponse[AlertResponse])
async def list_alerts(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    severity: Optional[str] = Query(None),
    service: Optional[str] = Query(None),
    is_resolved: Optional[bool] = Query(False),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    q = select(SystemAlert)
    cq = select(func.count(SystemAlert.id))

    if severity:
        q = q.where(SystemAlert.severity == severity)
        cq = cq.where(SystemAlert.severity == severity)
    if service:
        q = q.where(SystemAlert.service == service)
        cq = cq.where(SystemAlert.service == service)
    if is_resolved is not None:
        q = q.where(SystemAlert.is_resolved == is_resolved)
        cq = cq.where(SystemAlert.is_resolved == is_resolved)

    total = (await db.execute(cq)).scalar() or 0
    result = await db.execute(
        q.order_by(SystemAlert.created_at.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )
    items = result.scalars().all()
    pages = (total + page_size - 1) // page_size
    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size, pages=pages)


@router.post("", response_model=AlertResponse, status_code=201)
async def create_alert(
    body: AlertCreate,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    ctx = get_audit_context()
    alert = SystemAlert(
        severity=body.severity,
        service=body.service,
        title=body.title,
        message=body.message,
        details=body.details,
        created_by_id=ctx.get("admin_id"),
    )
    db.add(alert)
    await db.commit()
    await db.refresh(alert)
    return AlertResponse.model_validate(alert)


@router.get("/{alert_id}", response_model=AlertResponse)
async def get_alert(
    alert_id: uuid.UUID,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(SystemAlert).where(SystemAlert.id == alert_id))
    alert = result.scalar_one_or_none()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    return AlertResponse.model_validate(alert)


@router.patch("/{alert_id}/resolve", response_model=AlertResponse)
async def resolve_alert(
    alert_id: uuid.UUID,
    body: AlertResolveRequest,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(SystemAlert).where(SystemAlert.id == alert_id))
    alert = result.scalar_one_or_none()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    if alert.is_resolved:
        raise HTTPException(status_code=400, detail="Alert already resolved")

    ctx = get_audit_context()
    alert.is_resolved = True
    alert.resolved_at = datetime.now(timezone.utc)
    alert.resolved_by_id = ctx.get("admin_id")
    alert.resolved_by_email = ctx.get("email")
    if body.resolution_note:
        alert.details = {**(alert.details or {}), "resolution_note": body.resolution_note}
    await db.commit()
    await db.refresh(alert)
    return AlertResponse.model_validate(alert)


@router.delete("/{alert_id}", status_code=204)
async def delete_alert(
    alert_id: uuid.UUID,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(SystemAlert).where(SystemAlert.id == alert_id))
    alert = result.scalar_one_or_none()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    await db.delete(alert)
    await db.commit()
