"""Request-scoped audit context — populated by auth dep, flushed after handler."""

import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

_audit_ctx: ContextVar[dict] = ContextVar("_audit_ctx", default={})


def set_audit_context(admin_id: uuid.UUID, email: str) -> None:
    _audit_ctx.set({"admin_id": admin_id, "email": email})


def get_audit_context() -> dict:
    return _audit_ctx.get({})


async def write_audit_log(
    db: AsyncSession,
    action: str,
    resource_type: str,
    request_method: str,
    request_path: str,
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None,
    resource_id: Optional[str] = None,
    old_value: Optional[dict] = None,
    new_value: Optional[dict] = None,
    success: bool = True,
    error_message: Optional[str] = None,
) -> None:
    from app.models.super_admin import SuperAdminAuditLog

    ctx = get_audit_context()
    if not ctx:
        return

    entry = SuperAdminAuditLog(
        admin_id=ctx["admin_id"],
        admin_email=ctx["email"],
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        request_method=request_method,
        request_path=request_path,
        ip_address=ip_address,
        user_agent=user_agent,
        old_value=old_value,
        new_value=new_value,
        success=success,
        error_message=error_message,
        created_at=datetime.now(timezone.utc),
    )
    db.add(entry)
    await db.commit()
