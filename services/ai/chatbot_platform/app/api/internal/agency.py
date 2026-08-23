"""
POST /internal/agency/ensure-login

Gives an org that was created without a password (e.g. via POST /api/v1/organizations, the
X-Platform-Key path used by super_admin and librechat_adapter's self-service setup flow — see
services/ai/librechat_adapter/app/setup/router.py) a real agency-portal login, so it can reach
JWT-gated routes like POST /agency/connections (HivaTrace's purpose=vetting registration)
without a second, separate org being created via the public /agency/auth/signup endpoint.

Same loopback + X-Internal-Secret posture as credentials.py/hiu.py; see _require_internal there
for the security invariants this reuses unchanged. Idempotent: if a User row already exists for
this org, its password is reset to the one supplied rather than creating a duplicate.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

import bcrypt
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, EmailStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.api.internal.credentials import _require_internal
from app.models.organization import Organization
from app.models.user import User

from fastapi import Depends

logger = logging.getLogger("hiva.platform.internal.agency")

router = APIRouter(prefix="/internal/agency", tags=["internal"])


class EnsureLoginRequest(BaseModel):
    org_id: uuid.UUID
    email: EmailStr
    password: str
    display_name: str = "Org Admin"


class EnsureLoginResponse(BaseModel):
    user_id: str
    created: bool


@router.post(
    "/ensure-login",
    response_model=EnsureLoginResponse,
    summary="[INTERNAL] Create or reset an org_admin login for an existing organization",
    include_in_schema=False,
)
async def ensure_login(
    body: EnsureLoginRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> EnsureLoginResponse:
    _require_internal(request)

    org = (await db.execute(select(Organization).where(Organization.id == body.org_id))).scalar_one_or_none()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")

    password_hash = bcrypt.hashpw(body.password.encode(), bcrypt.gensalt()).decode()
    existing = (await db.execute(select(User).where(User.email == body.email))).scalar_one_or_none()

    if existing:
        if existing.org_id != org.id:
            raise HTTPException(status_code=409, detail="This email is already registered to a different organization")
        existing.password_hash = password_hash
        existing.is_active = True
        await db.commit()
        return EnsureLoginResponse(user_id=str(existing.id), created=False)

    user = User(
        id=uuid.uuid4(),
        org_id=org.id,
        email=body.email,
        display_name=body.display_name,
        password_hash=password_hash,
        role="org_admin",
        is_active=True,
        accepted_at=datetime.now(timezone.utc),
    )
    db.add(user)
    await db.commit()
    return EnsureLoginResponse(user_id=str(user.id), created=True)
