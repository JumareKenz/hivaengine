"""
JWT-based authentication for the /api/v1/agency/* endpoints.

Token claims (issued by the auth service or manually for testing):
  {
    "sub":      "user-uuid",
    "org_id":   "org-uuid",
    "org_role": "org_admin" | "org_member" | "platform_admin",
    "exp":      <unix timestamp>,
    "iat":      <unix timestamp>
  }

Role hierarchy
──────────────
  platform_admin  →  can manage any org's connections
  org_admin       →  can CRUD connections for their own org
  org_member      →  can use chat + insights, read schema; cannot manage connections

Unlike the legacy AdminAuth (which has a bypass when ADMIN_API_KEY is unset),
this dependency has NO development-mode bypass.  If JWT_SECRET_KEY is not
configured the service refuses all requests.

Usage in route handlers
───────────────────────
    @router.get("/connections")
    async def list_connections(
        user: OrgUser = Depends(require_org_member),
        ...
    ):
        # user.org_id is guaranteed to be the caller's org
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import jwt
import httpx
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import settings

logger = logging.getLogger("hiva.agency_auth")

_bearer = HTTPBearer(auto_error=True)

# UUID pattern: chatbot platform tokens are raw org UUIDs
_UUID_RE = re.compile(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$',
    re.IGNORECASE,
)

# Internal URL for chatbot platform (same host, port 8400)
_CHATBOT_PLATFORM_URL = "http://127.0.0.1:8400"


@dataclass(frozen=True)
class OrgUser:
    """Decoded, validated JWT principal."""
    user_id: str
    org_id: str
    org_role: str   # org_admin | org_member | platform_admin


# ── Core dependency ───────────────────────────────────────────────────────────

async def get_current_org_user(
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
) -> OrgUser:
    """
    Decode and validate the Bearer token.

    Accepts two token formats:
    1. HS256 JWT (issued by /api/v1/agency/auth/token)
    2. Raw org UUID (issued by chatbot platform /api/v1/agency/auth/login)
       — validated via internal call to port 8400.

    Raises HTTP 401 on any failure.
    """
    token = credentials.credentials

    # ── Path 1: JWT ───────────────────────────────────────────────────────────
    try:
        secret = _get_jwt_secret()
        payload = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            options={"require": ["sub", "org_id", "org_role", "exp"]},
        )
        user_id = payload.get("sub") or payload.get("user_id", "")
        org_id = payload.get("org_id", "")
        org_role = payload.get("org_role", "")
        if not org_id or not org_role:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token is missing org_id or org_role claims",
            )
        return OrgUser(user_id=user_id, org_id=org_id, org_role=org_role)
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except HTTPException:
        raise
    except jwt.InvalidTokenError:
        pass  # fall through to UUID path

    # ── Path 2: UUID org token from chatbot platform ──────────────────────────
    if _UUID_RE.match(token):
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(
                    f"{_CHATBOT_PLATFORM_URL}/api/v1/agency/chatbots",
                    headers={"Authorization": f"Bearer {token}"},
                    params={"limit": 1},
                )
            if resp.status_code == 200:
                # UUID is a valid live org token; org_id == the UUID itself
                logger.debug("UUID token validated via chatbot platform: %s…", token[:8])
                return OrgUser(
                    user_id=f"user-{token}",
                    org_id=token,
                    org_role="org_admin",
                )
            logger.warning("UUID token rejected by chatbot platform (HTTP %s)", resp.status_code)
        except Exception as exc:
            logger.warning("UUID token validation call failed: %s", exc)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid authentication token",
        headers={"WWW-Authenticate": "Bearer"},
    )


# ── Role-checking dependencies ────────────────────────────────────────────────

def _check_role(user: OrgUser, required: str) -> OrgUser:
    allowed = {required, "platform_admin"}
    if user.org_role not in allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Role '{user.org_role}' is not permitted for this action. "
                f"Required: {required} or platform_admin."
            ),
        )
    return user


async def require_org_admin(
    user: OrgUser = Depends(get_current_org_user),
) -> OrgUser:
    """
    Require org_admin (or platform_admin).
    Use for connection CREATE / UPDATE / DELETE / test / rotate-credentials.
    """
    return _check_role(user, "org_admin")


async def require_org_member(
    user: OrgUser = Depends(get_current_org_user),
) -> OrgUser:
    """
    Require org_member, org_admin, or platform_admin.
    Use for chat queries, insight generation, and schema reads.
    """
    if user.org_role not in ("org_member", "org_admin", "platform_admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Authenticated users with org_member role or higher are required.",
        )
    return user


# ── Helper ────────────────────────────────────────────────────────────────────

def _get_jwt_secret() -> str:
    """
    Resolve JWT_SECRET_KEY from Vault (preferred) or settings.
    Raises HTTP 503 if neither is configured.
    """
    # Try Vault first
    try:
        from app.core.vault_client import get_vault_client
        vault = get_vault_client()
        if vault:
            return vault.get_jwt_secret()
    except Exception:
        pass

    secret = settings.JWT_SECRET_KEY
    if not secret:
        logger.critical(
            "JWT_SECRET_KEY is not configured; all /api/v1/agency/* requests will fail."
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is not configured on this server.",
        )
    return secret
