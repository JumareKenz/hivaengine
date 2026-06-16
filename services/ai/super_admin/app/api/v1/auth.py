"""Super admin authentication endpoints."""

import logging
import uuid
from datetime import datetime, timedelta, timezone

import redis.asyncio as aioredis
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_super_admin
from app.core.config import settings
from app.core.security import (
    create_access_token,
    create_refresh_token,
    generate_refresh_jti,
    hash_password,
    sha256_hex,
    verify_password,
)
from app.models.super_admin import SuperAdmin, SuperAdminSession
from app.schemas.auth import (
    AdminProfile,
    ChangePasswordRequest,
    CreateSuperAdminRequest,
    LoginRequest,
    SuperAdminListItem,
    TokenResponse,
    UpdateSuperAdminRequest,
)
from app.schemas.common import MessageResponse, PaginatedResponse

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_COOKIE = "hiva_sa_refresh"
RATE_LIMIT_PREFIX = "hiva:sa:rate:"
RATE_WINDOW_SECONDS = 60


async def _check_auth_rate_limit(request: Request) -> None:
    """Sliding-window rate limit on auth endpoints per IP."""
    ip = request.client.host if request.client else "unknown"
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    key_ip = forwarded or ip
    key = f"{RATE_LIMIT_PREFIX}{key_ip}"
    try:
        r = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
        async with r:
            now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
            pipe = r.pipeline()
            pipe.zremrangebyscore(key, 0, now_ms - RATE_WINDOW_SECONDS * 1000)
            pipe.zadd(key, {str(uuid.uuid4()): now_ms})
            pipe.zcard(key)
            pipe.expire(key, RATE_WINDOW_SECONDS)
            results = await pipe.execute()
            count = results[2]
            if count > settings.AUTH_RATE_LIMIT_PER_MINUTE:
                raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                                    detail="Too many login attempts. Try again in 60 seconds.")
    except HTTPException:
        raise
    except Exception:
        pass  # Redis unavailable — degrade gracefully


def _set_refresh_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=REFRESH_COOKIE,
        value=token,
        httponly=True,
        secure=True,
        samesite="strict",
        max_age=settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
        path="/api/v1/admin/auth",
    )


def _clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(key=REFRESH_COOKIE, path="/api/v1/admin/auth")


@router.post("/login", response_model=TokenResponse)
async def login(
    request: Request,
    response: Response,
    body: LoginRequest,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    await _check_auth_rate_limit(request)

    result = await db.execute(
        select(SuperAdmin).where(SuperAdmin.email == body.email.lower())
    )
    admin = result.scalar_one_or_none()
    if not admin or not verify_password(body.password, admin.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Invalid email or password")
    if not admin.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account deactivated")

    ip = request.client.host if request.client else None
    jti = generate_refresh_jti()
    refresh_tok = create_refresh_token(admin.id, jti)

    session = SuperAdminSession(
        admin_id=admin.id,
        refresh_token_hash=sha256_hex(jti),
        ip_address=ip,
        user_agent=request.headers.get("User-Agent"),
        expires_at=datetime.now(timezone.utc) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
    )
    db.add(session)
    await db.flush()

    access_tok = create_access_token(admin.id, session.id, admin.email)

    await db.execute(
        update(SuperAdmin).where(SuperAdmin.id == admin.id)
        .values(last_login_at=datetime.now(timezone.utc))
    )
    await db.commit()
    await db.refresh(session)

    _set_refresh_cookie(response, refresh_tok)
    logger.info("Super admin login: %s from %s", admin.email, ip)
    return TokenResponse(
        access_token=access_tok,
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


@router.post("/refresh", response_model=TokenResponse)
async def refresh_token(
    response: Response,
    hiva_sa_refresh: str | None = Cookie(default=None),
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    if not hiva_sa_refresh:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="No refresh token")

    from app.core.security import decode_token
    payload = decode_token(hiva_sa_refresh)
    if payload.get("type") != "refresh":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token type")

    jti = payload.get("jti")
    admin_id_raw = payload.get("sub")
    if not jti or not admin_id_raw:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Malformed token")

    jti_hash = sha256_hex(jti)
    session_result = await db.execute(
        select(SuperAdminSession).where(
            SuperAdminSession.refresh_token_hash == jti_hash,
            SuperAdminSession.revoked_at.is_(None),
        )
    )
    session = session_result.scalar_one_or_none()
    if not session or session.expires_at < datetime.now(timezone.utc):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired")

    admin_id = uuid.UUID(admin_id_raw)
    admin_result = await db.execute(
        select(SuperAdmin).where(SuperAdmin.id == admin_id, SuperAdmin.is_active.is_(True))
    )
    admin = admin_result.scalar_one_or_none()
    if not admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account inactive")

    # Rotate: revoke old session, issue new one (refresh token rotation)
    await db.execute(
        update(SuperAdminSession).where(SuperAdminSession.id == session.id)
        .values(revoked_at=datetime.now(timezone.utc))
    )

    new_jti = generate_refresh_jti()
    new_refresh = create_refresh_token(admin.id, new_jti)
    new_session = SuperAdminSession(
        admin_id=admin.id,
        refresh_token_hash=sha256_hex(new_jti),
        ip_address=session.ip_address,
        user_agent=session.user_agent,
        expires_at=datetime.now(timezone.utc) + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
    )
    db.add(new_session)
    await db.flush()
    new_access = create_access_token(admin.id, new_session.id, admin.email)
    await db.commit()

    _set_refresh_cookie(response, new_refresh)
    return TokenResponse(
        access_token=new_access,
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


@router.post("/logout", response_model=MessageResponse)
async def logout(
    response: Response,
    admin: SuperAdmin = Depends(require_super_admin),
    hiva_sa_refresh: str | None = Cookie(default=None),
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    if hiva_sa_refresh:
        from app.core.security import decode_token
        try:
            payload = decode_token(hiva_sa_refresh)
            jti = payload.get("jti")
            if jti:
                await db.execute(
                    update(SuperAdminSession)
                    .where(SuperAdminSession.refresh_token_hash == sha256_hex(jti))
                    .values(revoked_at=datetime.now(timezone.utc))
                )
                await db.commit()
        except Exception:
            pass
    _clear_refresh_cookie(response)
    return MessageResponse(message="Logged out")


@router.get("/me", response_model=AdminProfile)
async def get_me(admin: SuperAdmin = Depends(require_super_admin)) -> AdminProfile:
    return AdminProfile.model_validate(admin)


@router.patch("/me/password", response_model=MessageResponse)
async def change_password(
    body: ChangePasswordRequest,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    if not verify_password(body.current_password, admin.password_hash):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Current password incorrect")
    await db.execute(
        update(SuperAdmin).where(SuperAdmin.id == admin.id)
        .values(password_hash=hash_password(body.new_password))
    )
    # Revoke all active sessions (force re-login everywhere)
    await db.execute(
        update(SuperAdminSession)
        .where(SuperAdminSession.admin_id == admin.id,
               SuperAdminSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(timezone.utc))
    )
    await db.commit()
    return MessageResponse(message="Password changed. All sessions revoked.")


# --- Admin management (root only) ---

@router.get("/admins", response_model=PaginatedResponse[SuperAdminListItem])
async def list_admins(
    page: int = 1,
    page_size: int = 20,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    from sqlalchemy import func
    total = (await db.execute(select(func.count(SuperAdmin.id)))).scalar() or 0
    result = await db.execute(
        select(SuperAdmin)
        .order_by(SuperAdmin.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    items = result.scalars().all()
    pages = (total + page_size - 1) // page_size
    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size, pages=pages)


@router.post("/admins", response_model=SuperAdminListItem, status_code=201)
async def create_admin(
    body: CreateSuperAdminRequest,
    current_admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
) -> SuperAdminListItem:
    if not current_admin.is_root:
        raise HTTPException(status_code=403, detail="Root admin required to create admins")
    existing = (await db.execute(
        select(SuperAdmin).where(SuperAdmin.email == body.email.lower())
    )).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=409, detail="Email already registered")
    new_admin = SuperAdmin(
        email=body.email.lower(),
        name=body.name,
        password_hash=hash_password(body.password),
        is_root=body.is_root,
    )
    db.add(new_admin)
    await db.commit()
    await db.refresh(new_admin)
    return SuperAdminListItem.model_validate(new_admin)


@router.patch("/admins/{admin_id}", response_model=SuperAdminListItem)
async def update_admin(
    admin_id: uuid.UUID,
    body: UpdateSuperAdminRequest,
    current_admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
) -> SuperAdminListItem:
    if not current_admin.is_root:
        raise HTTPException(status_code=403, detail="Root admin required")
    result = await db.execute(select(SuperAdmin).where(SuperAdmin.id == admin_id))
    target = result.scalar_one_or_none()
    if not target:
        raise HTTPException(status_code=404, detail="Admin not found")
    if target.is_root and body.is_active is False:
        raise HTTPException(status_code=400, detail="Cannot deactivate root admin")
    updates = body.model_dump(exclude_none=True)
    await db.execute(update(SuperAdmin).where(SuperAdmin.id == admin_id).values(**updates))
    await db.commit()
    await db.refresh(target)
    return SuperAdminListItem.model_validate(target)
