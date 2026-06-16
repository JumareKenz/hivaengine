"""
POST /api/v1/portal/auth/register

Thin alias over the existing platform org registration logic.
Auth: X-Master-Key header (PLATFORM_MASTER_KEY).
Returns: org_id + one-time API key.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.platform_db import get_platform_db, is_platform_db_available
from app.repositories.org_api_key_repo import OrgApiKeyRepository, generate_key, hash_key

router = APIRouter()


class PortalRegisterRequest(BaseModel):
    org_name: str = Field(..., min_length=1, max_length=255)
    tier: str = Field("standard", pattern=r"^(standard|enterprise|trial)$")
    contact_email: Optional[str] = None


class PortalRegisterResponse(BaseModel):
    org_id: str
    org_name: str
    tier: str
    api_key: str = Field(..., description="Shown once — store securely. SHA-256 hashed server-side.")
    api_key_prefix: str
    created_at: str


async def _require_master_key(
    x_master_key: Optional[str] = Header(None, alias="X-Master-Key"),
) -> None:
    master = settings.PLATFORM_MASTER_KEY
    if not master:
        raise HTTPException(status_code=503, detail="Platform master key not configured")
    if not x_master_key:
        raise HTTPException(status_code=401, detail="Missing X-Master-Key header")
    if hash_key(x_master_key) != hash_key(master):
        raise HTTPException(status_code=403, detail="Invalid master key")


@router.post(
    "/auth/register",
    response_model=PortalRegisterResponse,
    status_code=201,
    summary="Register a new organisation and receive a one-time API key",
)
async def portal_register(
    body: PortalRegisterRequest,
    _: None = Depends(_require_master_key),
) -> PortalRegisterResponse:
    """
    Idempotent by slug — if the slug already exists the INSERT is ignored and
    a new API key is still issued for that org.  Useful for re-provisioning.
    """
    if not is_platform_db_available():
        raise HTTPException(status_code=503, detail="Platform database unavailable")

    pool = get_platform_db()
    org_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    slug = re.sub(r"[^a-z0-9]+", "-", body.org_name.lower()).strip("-")[:64]

    async with pool.acquire() as db:
        await db.execute(
            """
            INSERT INTO orgs (id, slug, name, tier, db_conn_limit)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (slug) DO NOTHING
            """,
            org_id, slug, body.org_name, body.tier, 3,
        )
        # If slug already existed, get the real org_id
        row = await db.fetchrow("SELECT id FROM orgs WHERE slug = $1", slug)
        if row:
            org_id = row["id"]

    raw_key, key_hash, key_prefix = generate_key()
    key_repo = OrgApiKeyRepository(pool)
    await key_repo.create(
        org_id=org_id,
        name="portal-default",
        key_hash=key_hash,
        key_prefix=key_prefix,
        org_role="org_admin",
    )

    return PortalRegisterResponse(
        org_id=org_id,
        org_name=body.org_name,
        tier=body.tier,
        api_key=raw_key,
        api_key_prefix=key_prefix,
        created_at=now.isoformat(),
    )
