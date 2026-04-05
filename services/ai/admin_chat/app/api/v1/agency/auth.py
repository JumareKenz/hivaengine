"""
RS256 JWT authentication for /api/v1/agency/* endpoints.

Tokens are issued by Port 8400 (chatbot_platform) via Vault Transit.
Verification here uses the RS256 public key only — no Vault access required.

Token claims (set by VaultTransitSigner on Port 8400):
  {
    "sub":      "org-uuid",
    "org_id":   "org-uuid",
    "org_role": "org_admin" | "org_viewer",
    "org_name": "...",
    "state_code": "OS",
    "exp":      <unix timestamp>,
    "iat":      <unix timestamp>,
    "iss":      "hiva-auth",
    "jti":      "uuid",
    "type":     "access"
  }

Role hierarchy:
  platform_admin  →  can manage any org's connections
  org_admin       →  can CRUD connections for their own org
  org_viewer      →  read-only: chat + insights + schema

NO development-mode bypass. If the public key is missing the service
refuses all requests immediately with HTTP 503.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import jwt as pyjwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import settings

logger = logging.getLogger("hiva.agency_auth")

_bearer = HTTPBearer(auto_error=True)


# ---------------------------------------------------------------------------
# Public key — loaded once at module import time
# ---------------------------------------------------------------------------

def _load_public_key() -> str:
    path = Path(settings.JWT_PUBLIC_KEY_PATH)
    if not path.exists():
        raise RuntimeError(
            f"RS256 public key not found at {path}. "
            "Ensure /opt/hiva/keys/jwt-public.pem exists before starting the service."
        )
    return path.read_text()


try:
    _PUBLIC_KEY_PEM: str = _load_public_key()
    logger.info("RS256 public key loaded from %s", settings.JWT_PUBLIC_KEY_PATH)
except RuntimeError as _e:
    logger.critical("FATAL: %s", _e)
    _PUBLIC_KEY_PEM = ""   # all decode attempts will raise 503


# ---------------------------------------------------------------------------
# Principal
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class OrgUser:
    """Decoded, validated RS256 JWT principal."""
    user_id: str
    org_id: str
    org_role: str   # org_admin | org_viewer | platform_admin


# ---------------------------------------------------------------------------
# Core dependency
# ---------------------------------------------------------------------------

async def get_current_org_user(
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
) -> OrgUser:
    """
    Decode and validate the RS256 Bearer token issued by Port 8400.
    Raises HTTP 401 on invalid/expired token.
    Raises HTTP 503 if the public key was not loaded at startup.
    """
    if not _PUBLIC_KEY_PEM:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is not configured: RS256 public key missing.",
        )

    token = credentials.credentials
    try:
        payload = pyjwt.decode(
            token,
            _PUBLIC_KEY_PEM,
            algorithms=["RS256"],
            options={"require": ["sub", "org_id", "org_role", "exp"]},
        )
    except pyjwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except pyjwt.InvalidTokenError as exc:
        logger.debug("Invalid token: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    org_id = payload.get("org_id", "")
    org_role = payload.get("org_role", "")
    user_id = payload.get("sub", "")

    if not org_id or not org_role:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token is missing org_id or org_role claims",
        )

    return OrgUser(user_id=user_id, org_id=org_id, org_role=org_role)


# ---------------------------------------------------------------------------
# Role-checking dependencies
# ---------------------------------------------------------------------------

def _check_role(user: OrgUser, minimum: str) -> OrgUser:
    _hierarchy = {"org_viewer": 0, "org_admin": 1, "platform_admin": 2}
    user_level = _hierarchy.get(user.org_role, -1)
    required_level = _hierarchy.get(minimum, 999)
    if user_level < required_level:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Role '{user.org_role}' is not permitted for this action. "
                f"Required: {minimum} or higher."
            ),
        )
    return user


async def require_org_admin(
    user: OrgUser = Depends(get_current_org_user),
) -> OrgUser:
    """Require org_admin or platform_admin."""
    return _check_role(user, "org_admin")


async def require_org_member(
    user: OrgUser = Depends(get_current_org_user),
) -> OrgUser:
    """Require org_viewer, org_admin, or platform_admin (any authenticated org user)."""
    return _check_role(user, "org_viewer")
