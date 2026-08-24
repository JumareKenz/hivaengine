"""
3-tier authentication:
  - Public: no auth (identified by chatbot slug)
  - Org Admin: X-API-Key header (hashed, looked up in api_keys table)
  - Platform Admin: X-Platform-Key header (matches PLATFORM_ADMIN_KEY)

Org Admin keys may additionally carry a `scope` (which product surfaces they're allowed to call)
and a `chatbot_id` (which single chatbot they're restricted to) — see require_scoped_org below.
get_current_org itself stays unscoped/unchanged for any caller not yet updated to use it.
"""

import hashlib
import logging
import secrets
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import APIKeyHeader
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.models.organization import ApiKey, Organization
from app.services import hiu_ledger

logger = logging.getLogger(__name__)

platform_key_header = APIKeyHeader(name="X-Platform-Key", auto_error=False)
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode()).hexdigest()


def generate_api_key() -> tuple[str, str]:
    """Generate a raw API key and its prefix. Returns (raw_key, prefix)."""
    raw_key = f"cp_{secrets.token_urlsafe(32)}"
    prefix = raw_key[:10]
    return raw_key, prefix


async def _resolve_active_api_key(api_key: Optional[str], db: AsyncSession) -> ApiKey:
    """Shared by get_current_org and require_scoped_org: validates the header is present,
    hashes it, and looks up an active, non-expired ApiKey row. Raises 401 on any failure."""
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing X-API-Key header",
        )

    key_hash = hash_api_key(api_key)
    result = await db.execute(
        select(ApiKey)
        .where(ApiKey.key_hash == key_hash, ApiKey.is_active.is_(True))
        .limit(1)
    )
    db_key = result.scalar_one_or_none()

    if not db_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )

    if db_key.expires_at:
        # Handle timezone-aware vs naive datetime comparison
        expires_at = db_key.expires_at
        now = datetime.now(timezone.utc)
        if expires_at.tzinfo is None:
            # If expires_at is naive, assume it's UTC
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at < now:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="API key expired",
            )

    return db_key


async def _load_active_org(organization_id: uuid.UUID, db: AsyncSession) -> Organization:
    result = await db.execute(
        select(Organization)
        .where(Organization.id == organization_id, Organization.is_active.is_(True))
    )
    org = result.scalar_one_or_none()
    if not org:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization is inactive",
        )
    return org


async def get_current_org(
    api_key: Optional[str] = Depends(api_key_header),
    db: AsyncSession = Depends(get_db),
) -> Organization:
    """Authenticate org admin via X-API-Key header. Unscoped: valid against any product
    surface, exactly as before this module gained scope support — existing keys (scope=NULL)
    and any caller still using this dependency directly are unaffected."""
    db_key = await _resolve_active_api_key(api_key, db)

    await db.execute(
        update(ApiKey)
        .where(ApiKey.id == db_key.id)
        .values(last_used_at=datetime.now(timezone.utc))
    )

    return await _load_active_org(db_key.organization_id, db)


def require_scoped_org(
    scope: str,
    *,
    collection_level: bool = False,
    hiu_category: Optional[str] = None,
    hiu_action: Optional[str] = None,
):
    """Dependency factory: like get_current_org, but rejects a key whose `scope` doesn't
    include this surface, and enforces a key's `chatbot_id` restriction (if any). A key with
    scope=None (every key issued before scoping existed) is unrestricted and passes both checks
    unchanged.

    hiu_category/hiu_action (pass both together): meter this route at a specific HIU_ACTIONS
    cost instead of the coarser cost_for(scope) default — use when a route's real action is
    more specific than "this scope's typical call" (none of chatbot_platform's three scopes
    need this today — documents/chatbots/vetting each correspond to one real action — but
    admin_chat's hivalink/dhis2 scopes each span several; see agency/auth.py's equivalent).

    `chatbot_id` below has no Depends(...): FastAPI resolves it from the enclosing route's own
    `{chatbot_id}` path parameter when present (chatbots.py, documents.py), and simply stays
    None on routes with no such parameter (vetting.py — HivaTrace has no chatbot concept, so a
    chatbot_id restriction is never checked there regardless of collection_level).

    collection_level=True marks a route that manages the org's whole collection of chatbots
    (create, list) rather than one specific chatbot — e.g. chatbots.py's create_chatbot/
    list_chatbots. A chatbot_id-restricted key is always rejected here: by definition it may
    act on only one chatbot, and these routes have no single chatbot_id to check it against."""

    async def _dependency(
        api_key: Optional[str] = Depends(api_key_header),
        chatbot_id: Optional[uuid.UUID] = None,
        db: AsyncSession = Depends(get_db),
    ) -> Organization:
        db_key = await _resolve_active_api_key(api_key, db)

        if db_key.scope is not None and scope not in db_key.scope:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"This API key is not scoped for '{scope}' (allowed: {db_key.scope})",
            )

        if db_key.chatbot_id is not None:
            if collection_level:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="This API key is restricted to a single chatbot and cannot manage "
                    "the organization's chatbot collection",
                )
            if chatbot_id is not None and db_key.chatbot_id != chatbot_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="This API key is restricted to a different chatbot",
                )

        await db.execute(
            update(ApiKey)
            .where(ApiKey.id == db_key.id)
            .values(last_used_at=datetime.now(timezone.utc))
        )

        org = await _load_active_org(db_key.organization_id, db)

        from shared.hiu import HiuDailyAllowanceExhausted, HiuInsufficientBalance  # lazy: see module docstring

        try:
            await hiu_ledger.debit(
                db, str(org.id), scope,
                reference=str(db_key.id), category=hiu_category, action=hiu_action,
            )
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

        return org

    return _dependency


async def require_platform_admin(
    platform_key: Optional[str] = Depends(platform_key_header),
) -> bool:
    """Authenticate platform admin via X-Platform-Key header."""
    if not platform_key or platform_key != settings.PLATFORM_ADMIN_KEY:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing platform admin key",
        )
    return True
