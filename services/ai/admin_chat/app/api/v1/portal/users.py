"""
Portal user account endpoints (self-service, one user = one org).

POST /api/v1/portal/users/register  — create account + org, returns JWT
POST /api/v1/portal/users/login     — email + password → JWT
GET  /api/v1/portal/users/me        — current user info (requires JWT)

Tokens are HS256, signed with PORTAL_JWT_SECRET, valid 24 h (configurable).
The token carries the same claims as RS256 org tokens so existing portal
endpoints accept them via the added HS256 path in agency/auth.py.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone, timedelta
from typing import Optional

import jwt as pyjwt
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr, Field, model_validator

from app.api.v1.agency.auth import OrgUser, get_current_org_user
from app.core.config import settings
from app.core.platform_db import get_platform_db, is_platform_db_available

router = APIRouter(prefix="/users", tags=["portal-users"])


# ── Helpers ───────────────────────────────────────────────────────────────────

def _require_portal_db() -> None:
    if not is_platform_db_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Platform database unavailable",
        )


def _require_jwt_secret() -> str:
    secret = settings.PORTAL_JWT_SECRET
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Portal authentication not configured: PORTAL_JWT_SECRET missing",
        )
    return secret


def _hash_password(password: str) -> str:
    import bcrypt
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def _verify_password(plain: str, hashed: str) -> bool:
    import bcrypt
    try:
        return bcrypt.checkpw(plain.encode(), hashed.encode())
    except Exception:
        return False


def _issue_jwt(user_id: str, org_id: str, email: str) -> str:
    secret = _require_jwt_secret()
    now = datetime.now(timezone.utc)
    exp = now + timedelta(minutes=settings.PORTAL_JWT_EXPIRE_MINUTES)
    payload = {
        "sub": user_id,
        "org_id": org_id,
        "org_role": "org_admin",
        "email": email,
        "iss": "hiva-portal",
        "type": "portal_user",
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "jti": str(uuid.uuid4()),
    }
    return pyjwt.encode(payload, secret, algorithm="HS256")


# ── Schemas ───────────────────────────────────────────────────────────────────

class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    name: str = Field(..., min_length=1, max_length=255)
    display_name: Optional[str] = Field(None, max_length=255)


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class AuthOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int  # seconds
    user_id: str
    org_id: str
    email: str
    display_name: Optional[str]


class UserMeOut(BaseModel):
    user_id: str
    org_id: str
    org_role: str
    email: str
    display_name: Optional[str]
    is_active: bool
    last_login_at: Optional[str]
    created_at: str


class UpdateMeIn(BaseModel):
    display_name: Optional[str] = Field(None, max_length=255)
    name: Optional[str] = Field(None, min_length=1, max_length=255, description="Organisation/account name")

    @model_validator(mode="before")
    @classmethod
    def _accept_username_alias(cls, data: object) -> object:
        if isinstance(data, dict) and "username" in data and "display_name" not in data:
            data = dict(data)
            data["display_name"] = data.pop("username")
        return data


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(..., min_length=8, max_length=128)


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post(
    "/register",
    response_model=AuthOut,
    status_code=201,
    summary="Self-service account registration — creates org + user, returns JWT",
)
async def register(body: RegisterIn) -> AuthOut:
    _require_portal_db()
    _require_jwt_secret()

    pool = get_platform_db()
    email_lower = body.email.lower()
    now = datetime.now(timezone.utc)

    async with pool.acquire() as db:
        existing = await db.fetchval(
            "SELECT id FROM portal_users WHERE LOWER(email) = $1",
            email_lower,
        )
        if existing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email already exists",
            )

        # Create org
        org_id = str(uuid.uuid4())
        slug = re.sub(r"[^a-z0-9]+", "-", body.name.lower()).strip("-")[:64]
        base_slug = slug
        # Resolve slug collisions
        for i in range(1, 10):
            taken = await db.fetchval("SELECT 1 FROM orgs WHERE slug = $1", slug)
            if not taken:
                break
            slug = f"{base_slug}-{i}"

        await db.execute(
            """
            INSERT INTO orgs (id, slug, name, tier, db_conn_limit)
            VALUES ($1, $2, $3, 'standard', 3)
            """,
            org_id, slug, body.name,
        )

        # Create user
        user_id = str(uuid.uuid4())
        pw_hash = _hash_password(body.password)
        await db.execute(
            """
            INSERT INTO portal_users
                (id, org_id, email, display_name, password_hash, created_at, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6, $6)
            """,
            user_id, org_id, email_lower, body.display_name, pw_hash, now,
        )

    token = _issue_jwt(user_id, org_id, email_lower)
    return AuthOut(
        access_token=token,
        expires_in=settings.PORTAL_JWT_EXPIRE_MINUTES * 60,
        user_id=user_id,
        org_id=org_id,
        email=email_lower,
        display_name=body.display_name,
    )


@router.post(
    "/login",
    response_model=AuthOut,
    summary="Login with email and password, returns JWT",
)
async def login(body: LoginIn) -> AuthOut:
    _require_portal_db()
    _require_jwt_secret()

    pool = get_platform_db()
    email_lower = body.email.lower()

    async with pool.acquire() as db:
        row = await db.fetchrow(
            """
            SELECT id, org_id, display_name, password_hash, is_active
            FROM portal_users
            WHERE LOWER(email) = $1
            """,
            email_lower,
        )

    # Use constant-time-equivalent response to avoid user enumeration
    if not row or not _verify_password(body.password, row["password_hash"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )
    if not row["is_active"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is disabled",
        )

    # Update last_login_at (fire and forget)
    async with pool.acquire() as db:
        await db.execute(
            "UPDATE portal_users SET last_login_at = NOW() WHERE id = $1",
            row["id"],
        )

    token = _issue_jwt(row["id"], row["org_id"], email_lower)
    return AuthOut(
        access_token=token,
        expires_in=settings.PORTAL_JWT_EXPIRE_MINUTES * 60,
        user_id=row["id"],
        org_id=row["org_id"],
        email=email_lower,
        display_name=row["display_name"],
    )


@router.get(
    "/me",
    response_model=UserMeOut,
    summary="Return the currently authenticated portal user's profile",
)
async def me(user: OrgUser = Depends(get_current_org_user)) -> UserMeOut:
    _require_portal_db()

    pool = get_platform_db()
    async with pool.acquire() as db:
        row = await db.fetchrow(
            """
            SELECT id, org_id, email, display_name, is_active,
                   last_login_at, created_at
            FROM portal_users
            WHERE id = $1
            """,
            user.user_id,
        )

    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User profile not found",
        )

    return UserMeOut(
        user_id=row["id"],
        org_id=row["org_id"],
        org_role=user.org_role,
        email=row["email"],
        display_name=row["display_name"],
        is_active=row["is_active"],
        last_login_at=row["last_login_at"].isoformat() if row["last_login_at"] else None,
        created_at=row["created_at"].isoformat(),
    )


@router.patch(
    "/me",
    response_model=UserMeOut,
    summary="Update the current user's display name or organisation name",
)
async def update_me(
    body: UpdateMeIn,
    user: OrgUser = Depends(get_current_org_user),
) -> UserMeOut:
    _require_portal_db()

    if body.display_name is None and body.name is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="At least one field (display_name or name) must be provided",
        )

    pool = get_platform_db()
    now = datetime.now(timezone.utc)

    async with pool.acquire() as db:
        if body.display_name is not None:
            await db.execute(
                "UPDATE portal_users SET display_name = $1, updated_at = $2 WHERE id = $3",
                body.display_name, now, user.user_id,
            )

        if body.name is not None:
            await db.execute(
                "UPDATE orgs SET name = $1 WHERE id = $2",
                body.name, user.org_id,
            )

        row = await db.fetchrow(
            """
            SELECT id, org_id, email, display_name, is_active,
                   last_login_at, created_at
            FROM portal_users
            WHERE id = $1
            """,
            user.user_id,
        )

    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User profile not found",
        )

    return UserMeOut(
        user_id=row["id"],
        org_id=row["org_id"],
        org_role=user.org_role,
        email=row["email"],
        display_name=row["display_name"],
        is_active=row["is_active"],
        last_login_at=row["last_login_at"].isoformat() if row["last_login_at"] else None,
        created_at=row["created_at"].isoformat(),
    )


@router.post(
    "/me/change-password",
    status_code=204,
    summary="Change the current user's password",
)
async def change_password(
    body: ChangePasswordIn,
    user: OrgUser = Depends(get_current_org_user),
) -> None:
    _require_portal_db()

    pool = get_platform_db()
    async with pool.acquire() as db:
        row = await db.fetchrow(
            "SELECT password_hash FROM portal_users WHERE id = $1",
            user.user_id,
        )

    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    if not _verify_password(body.current_password, row["password_hash"]):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Current password is incorrect")

    new_hash = _hash_password(body.new_password)
    async with pool.acquire() as db:
        await db.execute(
            "UPDATE portal_users SET password_hash = $1, updated_at = NOW() WHERE id = $2",
            new_hash, user.user_id,
        )
