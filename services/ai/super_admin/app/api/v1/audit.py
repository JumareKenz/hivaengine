"""Super admin audit log viewer and CSV export."""

import csv
import io
import uuid
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_super_admin
from app.models.super_admin import SuperAdmin, SuperAdminAuditLog
from app.schemas.audit import AuditLogEntry
from app.schemas.common import PaginatedResponse

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get("", response_model=PaginatedResponse[AuditLogEntry])
async def list_audit_logs(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    admin_email: Optional[str] = Query(None),
    action: Optional[str] = Query(None),
    resource_type: Optional[str] = Query(None),
    success: Optional[bool] = Query(None),
    from_date: Optional[datetime] = Query(None),
    to_date: Optional[datetime] = Query(None),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    q = select(SuperAdminAuditLog)
    cq = select(func.count(SuperAdminAuditLog.id))

    if admin_email:
        q = q.where(SuperAdminAuditLog.admin_email.ilike(f"%{admin_email}%"))
        cq = cq.where(SuperAdminAuditLog.admin_email.ilike(f"%{admin_email}%"))
    if action:
        q = q.where(SuperAdminAuditLog.action == action)
        cq = cq.where(SuperAdminAuditLog.action == action)
    if resource_type:
        q = q.where(SuperAdminAuditLog.resource_type == resource_type)
        cq = cq.where(SuperAdminAuditLog.resource_type == resource_type)
    if success is not None:
        q = q.where(SuperAdminAuditLog.success == success)
        cq = cq.where(SuperAdminAuditLog.success == success)
    if from_date:
        q = q.where(SuperAdminAuditLog.created_at >= from_date)
        cq = cq.where(SuperAdminAuditLog.created_at >= from_date)
    if to_date:
        q = q.where(SuperAdminAuditLog.created_at <= to_date)
        cq = cq.where(SuperAdminAuditLog.created_at <= to_date)

    total = (await db.execute(cq)).scalar() or 0
    result = await db.execute(
        q.order_by(SuperAdminAuditLog.created_at.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )
    items = result.scalars().all()
    pages = (total + page_size - 1) // page_size
    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size, pages=pages)


@router.get("/export")
async def export_audit_csv(
    from_date: Optional[datetime] = Query(None),
    to_date: Optional[datetime] = Query(None),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    q = select(SuperAdminAuditLog)
    if from_date:
        q = q.where(SuperAdminAuditLog.created_at >= from_date)
    if to_date:
        q = q.where(SuperAdminAuditLog.created_at <= to_date)
    q = q.order_by(SuperAdminAuditLog.created_at.desc()).limit(10000)

    result = await db.execute(q)
    logs = result.scalars().all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "id", "created_at", "admin_email", "action", "resource_type",
        "resource_id", "request_method", "request_path", "ip_address",
        "success", "error_message",
    ])
    for log in logs:
        writer.writerow([
            str(log.id), log.created_at.isoformat(), log.admin_email,
            log.action, log.resource_type, log.resource_id or "",
            log.request_method, log.request_path, log.ip_address or "",
            log.success, log.error_message or "",
        ])

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=hiva_audit_logs.csv"},
    )


@router.get("/{log_id}", response_model=AuditLogEntry)
async def get_audit_log(
    log_id: uuid.UUID,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(SuperAdminAuditLog).where(SuperAdminAuditLog.id == log_id)
    )
    log = result.scalar_one_or_none()
    if not log:
        raise HTTPException(status_code=404, detail="Audit log entry not found")
    return AuditLogEntry.model_validate(log)
