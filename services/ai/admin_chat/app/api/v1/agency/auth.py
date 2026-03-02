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
from dataclasses import dataclass
from typing import Optional

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import settings

logger = logging.getLogger("hiva.agency_auth")

_bearer = HTTPBearer(auto_error=True)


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
    Decode and validate the Bearer JWT.
    Raises HTTP 401 on any failure (expired, invalid signature, missing claims).
    """
    secret = _get_jwt_secret()
    token = credentials.credentials

    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            options={"require": ["sub", "org_id", "org_role", "exp"]},
        )
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except jwt.InvalidTokenError as exc:
        logger.warning("JWT validation failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token",
            headers={"WWW-Authenticate": "Bearer"},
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
