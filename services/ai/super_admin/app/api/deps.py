"""FastAPI dependency injectors for super admin auth."""

import logging
import uuid
from datetime import datetime, timezone
from typing import AsyncGenerator

from fastapi import Cookie, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit_middleware import set_audit_context
from app.core.database import get_db
from app.core.security import decode_token
from app.models.super_admin import SuperAdmin, SuperAdminSession

logger = logging.getLogger(__name__)

bearer_scheme = HTTPBearer(auto_error=False)


async def require_super_admin(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> SuperAdmin:
    """Validate access token and session; set audit context."""
    token = None
    if credentials:
        token = credentials.credentials
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing Bearer token")

    payload = decode_token(token)
    if payload.get("type") != "access":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token type")

    session_id_raw = payload.get("session_id")
    admin_id_raw = payload.get("sub")
    if not session_id_raw or not admin_id_raw:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Malformed token")

    try:
        session_id = uuid.UUID(session_id_raw)
        admin_id = uuid.UUID(admin_id_raw)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Malformed token")

    session_result = await db.execute(
        select(SuperAdminSession).where(SuperAdminSession.id == session_id)
    )
    session = session_result.scalar_one_or_none()
    if not session or session.revoked_at or session.expires_at < datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired or revoked"
        )

    admin_result = await db.execute(
        select(SuperAdmin).where(SuperAdmin.id == admin_id, SuperAdmin.is_active.is_(True))
    )
    admin = admin_result.scalar_one_or_none()
    if not admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Account inactive or not found"
        )

    set_audit_context(admin.id, admin.email)
    return admin


async def require_root_admin(admin: SuperAdmin = Depends(require_super_admin)) -> SuperAdmin:
    if not admin.is_root:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Root admin required")
    return admin
