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
from fastapi import Depends, HTTPException, Security, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import settings

logger = logging.getLogger("hiva.agency_auth")

# auto_error=False on both so we can give a clean 401 when neither is supplied
_bearer = HTTPBearer(auto_error=False)
_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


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
    # Which product surfaces an *API-key*-authenticated caller may reach — None means
    # unrestricted. Always None for a JWT-authenticated human (see _validate_jwt): scoping is an
    # API-key-only concept, a logged-in org member is never restricted by it. Checked by
    # require_org_member_scoped/require_org_admin_scoped, not by the bare require_org_member/
    # require_org_admin below (which stay unscoped for any route not yet updated to use them).
    scope: Optional[list[str]] = None


# ---------------------------------------------------------------------------
# Core dependency
# ---------------------------------------------------------------------------

async def get_current_org_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
    api_key: Optional[str] = Security(_api_key_header),
) -> OrgUser:
    """
    Accept either an X-API-Key org key (DB lookup) or an RS256 Bearer JWT.

    Priority:
    1. X-API-Key header → hash and look up in org_api_keys table
    2. Authorization: Bearer <RS256 JWT> → verify with public key
    """
    # ── Path 1: org API key ───────────────────────────────────────────────────
    if api_key:
        user = await _validate_org_api_key(api_key)
        if user:
            return user
        # Key provided but not valid — fail fast, don't fall through to JWT
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or revoked API key",
        )

    # ── Path 2: RS256 Bearer JWT ──────────────────────────────────────────────
    if credentials:
        return _validate_jwt(credentials.credentials)

    # ── Neither provided ──────────────────────────────────────────────────────
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required. Provide X-API-Key or Authorization: Bearer <token>.",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def _validate_org_api_key(raw_key: str) -> Optional[OrgUser]:
    """
    Hash the raw key and look it up in the platform DB.
    Returns an OrgUser on success, None if key not found.
    Platform DB unavailability is treated as key-not-found (JWT path still works).
    """
    from app.repositories.org_api_key_repo import OrgApiKeyRepository, hash_key

    try:
        from app.core.platform_db import get_platform_db, is_platform_db_available
        if not is_platform_db_available():
            return None
        pool = get_platform_db()
    except Exception:
        return None

    repo = OrgApiKeyRepository(pool)
    try:
        row = await repo.get_by_hash(hash_key(raw_key))
    except Exception as exc:
        logger.warning("org_api_key DB lookup failed: %s", exc)
        return None

    if not row:
        return None

    # Fire-and-forget last_used_at — don't block the request
    import asyncio
    asyncio.ensure_future(repo.touch_last_used(row["id"]))

    return OrgUser(
        user_id=row["id"],
        org_id=row["org_id"],
        org_role=row["org_role"],
        scope=row.get("scope"),
    )


def _validate_jwt(token: str) -> OrgUser:
    """
    Validate a Bearer JWT.  Tries RS256 (issued by port 8400) first; if that
    fails falls through to HS256 for portal-user tokens (iss=hiva-portal,
    type=portal_user).  Raises HTTP 401/503 on failure.
    """
    # ── Path 1: RS256 (port 8400 org tokens) ─────────────────────────────────
    if _PUBLIC_KEY_PEM:
        try:
            payload = pyjwt.decode(
                token,
                _PUBLIC_KEY_PEM,
                algorithms=["RS256"],
                options={"require": ["sub", "org_id", "org_role", "exp"]},
            )
            org_id = payload.get("org_id", "")
            org_role = payload.get("org_role", "")
            if not org_id or not org_role:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Token is missing org_id or org_role claims",
                )
            return OrgUser(
                user_id=payload.get("sub", ""),
                org_id=org_id,
                org_role=org_role,
            )
        except pyjwt.ExpiredSignatureError:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token has expired",
                headers={"WWW-Authenticate": "Bearer"},
            )
        except pyjwt.InvalidTokenError:
            pass  # fall through to HS256

    # ── Path 2: HS256 portal-user tokens (issued by this service) ────────────
    from app.core.config import settings as _settings
    secret = _settings.PORTAL_JWT_SECRET
    if secret:
        try:
            payload = pyjwt.decode(
                token,
                secret,
                algorithms=["HS256"],
                options={"require": ["sub", "org_id", "org_role", "exp"]},
            )
            # Only accept tokens explicitly issued by the portal user system
            if payload.get("iss") != "hiva-portal" or payload.get("type") != "portal_user":
                raise pyjwt.InvalidTokenError("not a portal_user token")
            org_id = payload.get("org_id", "")
            org_role = payload.get("org_role", "")
            if not org_id or not org_role:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Token is missing org_id or org_role claims",
                )
            return OrgUser(
                user_id=payload.get("sub", ""),
                org_id=org_id,
                org_role=org_role,
            )
        except pyjwt.ExpiredSignatureError:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token has expired",
                headers={"WWW-Authenticate": "Bearer"},
            )
        except pyjwt.InvalidTokenError:
            pass  # fall through to final error

    if not _PUBLIC_KEY_PEM and not secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is not configured: no signing key available.",
        )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid authentication token",
        headers={"WWW-Authenticate": "Bearer"},
    )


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


def _check_scope(user: OrgUser, surface: str) -> OrgUser:
    """A key with scope=None (every key issued before scoping existed, and every
    JWT-authenticated human) is unrestricted and passes unchanged. A scoped key not listing
    `surface` is rejected — same semantics as chatbot_platform's require_scoped_org."""
    if user.scope is not None and surface not in user.scope:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"This API key is not scoped for '{surface}' (allowed: {user.scope})",
        )
    return user


async def debit_hiu_action(user: OrgUser, surface: str, *, category: str, action: str) -> None:
    """Meters a specific, precisely-known action (e.g. one of agency/insights.py's five
    insight_type values, resolved from the request body only after it's parsed — too late for a
    Depends()-level dependency to know, which is why this is exposed for a route handler to call
    directly rather than folded into require_org_member_scoped's automatic debit below).

    chatbot_platform owns the ledger (see services/ai/shared/hiu/__init__.py); reached over the
    same X-Internal-Secret/PLATFORM_8400_INTERNAL_URL bridge already used throughout this
    service. Fails OPEN if the ledger service is unreachable — only a genuine 402 (balance
    actually insufficient) blocks the call."""
    from app.core.config import settings
    from shared.hiu import (  # lazy: shared may be unmounted locally
        HiuClient,
        HiuDailyAllowanceExhausted,
        HiuInsufficientBalance,
    )

    client = HiuClient(settings.PLATFORM_8400_INTERNAL_URL, settings.INTERNAL_BRIDGE_SECRET or "")
    try:
        await client.debit(user.org_id, surface, reference=user.user_id, category=category, action=action)
    except HiuDailyAllowanceExhausted as exc:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={"message": str(exc), "code": "daily_allowance_exhausted", "resets_at": exc.resets_at},
        )
    except HiuInsufficientBalance as exc:
        raise HTTPException(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            detail={"message": str(exc), "code": "insufficient_balance", "balance": exc.balance},
        )


async def _debit_hiu(
    user: OrgUser, surface: str, *, category: Optional[str] = None, action: Optional[str] = None
) -> None:
    """The automatic path require_org_member_scoped/require_org_admin_scoped call after their
    scope check passes — meters every scoped call whether the caller is a logged-in human
    portal user or an API-key partner, since HIU tracks whole-product usage, not just partner
    API access. category/action (pass both) meter a route's one, fixed, always-the-same action
    at a specific HIU_ACTIONS cost instead of the coarser cost_for(scope) default; leave both
    None for routes with no single well-defined action (e.g. metadata lookups)."""
    await debit_hiu_action(user, surface, category=category, action=action)


def require_org_member_scoped(
    surface: str, *, hiu_category: Optional[str] = None, hiu_action: Optional[str] = None, meter: bool = True,
):
    """Dependency factory: require_org_member plus a product-surface scope check and (by
    default) HIU metering. Use on any route that belongs to one specific product (e.g.
    'hivalink' for agency/*, 'dhis2' for portal/dhis2.py, nlq.py, connections.py,
    chat_sessions.py, report_builder.py).

    hiu_category/hiu_action (pass both together): meter this specific action's real cost
    instead of the coarser per-scope default — most routes in a 'dhis2'/'hivalink'-scoped
    router are NOT interchangeable (a metadata lookup and a full analytics query cost
    different real amounts), so most call sites should pass these rather than rely on the
    default.

    meter=False: skip the automatic debit entirely — for a route whose actual action can only
    be known after its request body is parsed (agency/insights.py's insight_type), which the
    route handler must then debit explicitly via debit_hiu_action() once it knows what it's
    doing. Still enforces the scope check."""

    async def _dependency(user: OrgUser = Depends(require_org_member)) -> OrgUser:
        _check_scope(user, surface)
        if meter:
            await _debit_hiu(user, surface, category=hiu_category, action=hiu_action)
        return user

    return _dependency


def require_org_admin_scoped(
    surface: str, *, hiu_category: Optional[str] = None, hiu_action: Optional[str] = None, meter: bool = True,
):
    """Same as require_org_member_scoped, but additionally requires org_admin (or
    platform_admin) — for the admin-only routes within a scoped product surface."""

    async def _dependency(user: OrgUser = Depends(require_org_admin)) -> OrgUser:
        _check_scope(user, surface)
        if meter:
            await _debit_hiu(user, surface, category=hiu_category, action=hiu_action)
        return user

    return _dependency


def require_org_member_any_scope(
    surfaces: list[str], *, hiu_category: str, hiu_action: str,
):
    """For a route genuinely shared across multiple products (e.g. portal/export.py's PDF/PPTX/
    DOCX generation, usable by both hivalink- and dhis2-scoped callers) — passes if the key is
    unrestricted OR lists ANY of `surfaces`, rather than requiring one specific surface. Always
    meters at the given action (report/dashboard generation has one real cost regardless of
    which product's data is being exported)."""

    async def _dependency(user: OrgUser = Depends(require_org_member)) -> OrgUser:
        if user.scope is not None and not any(s in user.scope for s in surfaces):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"This API key is not scoped for any of {surfaces} (allowed: {user.scope})",
            )
        await _debit_hiu(user, surfaces[0], category=hiu_category, action=hiu_action)
        return user

    return _dependency
