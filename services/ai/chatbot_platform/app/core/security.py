"""
3-tier authentication:
  - Public: no auth (identified by chatbot slug)
  - Org Admin: X-API-Key header (hashed, looked up in api_keys table)
  - Platform Admin: X-Platform-Key header (matches PLATFORM_ADMIN_KEY)
"""

import hashlib
import logging
import secrets
from datetime import datetime, timezone
from typing import Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import APIKeyHeader
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.models.organization import ApiKey, Organization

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


async def get_current_org(
    api_key: Optional[str] = Depends(api_key_header),
    db: AsyncSession = Depends(get_db),
) -> Organization:
    """Authenticate org admin via X-API-Key header."""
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

    # Update last_used_at
    await db.execute(
        update(ApiKey)
        .where(ApiKey.id == db_key.id)
        .values(last_used_at=datetime.now(timezone.utc))
    )

    # Load organization
    result = await db.execute(
        select(Organization)
        .where(Organization.id == db_key.organization_id, Organization.is_active.is_(True))
    )
    org = result.scalar_one_or_none()

    if not org:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization is inactive",
        )

    return org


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
