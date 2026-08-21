"""
/api/keys — Org API key management (GitHub/GitLab-style personal access tokens).

Auth
────
  • RS256 Bearer JWT issued by Port 8400 (org_admin / platform_admin)
  • Existing X-API-Key (org-scoped API key with org_admin role)

Security notes
──────────────
  • Raw keys are returned exactly ONCE in the POST response body.
  • Only a SHA-256 hash of the key is persisted in the database.
  • Keys can be revoked (DELETE) but never re-read.
  • Generation uses Python's secrets.token_bytes(32) — a CSPRNG backed by
    /dev/urandom on Linux, equivalent to Node's crypto.randomBytes(32).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator

from app.api.v1.agency.auth import OrgUser, require_org_admin
from app.core.platform_db import get_platform_db, is_platform_db_available
from app.repositories.org_api_key_repo import API_KEY_SCOPES, OrgApiKeyRepository, generate_key

logger = logging.getLogger("hiva.api_keys")

router = APIRouter()


# ── Request / Response models ─────────────────────────────────────────────────

class CreateKeyRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255, description="Human-readable name for the key")
    expires_at: Optional[str] = Field(
        None,
        description="Optional ISO-8601 expiry timestamp (e.g. 2027-01-01T00:00:00+00:00)",
    )
    scope: Optional[List[str]] = Field(
        None,
        description=(
            f"Restrict this key to specific product surfaces: {', '.join(API_KEY_SCOPES)}. "
            "Omit (or pass null) for an unrestricted key, unchanged from today's behavior."
        ),
    )

    @field_validator("scope")
    @classmethod
    def _validate_scope(cls, value: Optional[List[str]]) -> Optional[List[str]]:
        if value is None:
            return value
        unknown = sorted(set(value) - set(API_KEY_SCOPES))
        if unknown:
            raise ValueError(f"Unknown scope(s) {unknown}; must be a subset of {list(API_KEY_SCOPES)}")
        return value


class KeyOut(BaseModel):
    key_id: str
    name: str
    key_prefix: str
    org_role: str
    is_active: bool
    scope: Optional[List[str]] = None
    created_at: Optional[str] = None
    expires_at: Optional[str] = None
    last_used_at: Optional[str] = None


class CreateKeyResponse(KeyOut):
    api_key: str = Field(
        ...,
        description=(
            "The raw API key. Shown ONCE — store it securely. "
            "It cannot be retrieved again."
        ),
    )


class KeyListResponse(BaseModel):
    keys: List[KeyOut]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _require_platform_db() -> None:
    if not is_platform_db_available():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Platform database is not configured",
        )


def _fmt_dt(value) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post(
    "",
    response_model=CreateKeyResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new org API key (returns key once)",
)
async def create_api_key(
    body: CreateKeyRequest,
    user: OrgUser = Depends(require_org_admin),
    _: None = Depends(_require_platform_db),
) -> CreateKeyResponse:
    """
    Generate a new org-scoped API key using a CSPRNG (secrets.token_bytes).

    The raw key is returned exactly once in the response body.
    Only a SHA-256 hash of the key is persisted in the database.
    """
    pool = get_platform_db()
    raw_key, key_hash, key_prefix = generate_key()

    repo = OrgApiKeyRepository(pool)

    expires = None
    if body.expires_at:
        try:
            expires = datetime.fromisoformat(body.expires_at.replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid expires_at format. Use ISO-8601 (e.g. 2027-01-01T00:00:00Z).",
            )

    row = await repo.create(
        org_id=user.org_id,
        name=body.name,
        key_hash=key_hash,
        key_prefix=key_prefix,
        org_role="org_admin",
        created_by=user.user_id,
        expires_at=expires,
        scope=body.scope,
    )

    logger.info("Created API key %s for org %s by user %s", row["id"], user.org_id, user.user_id)

    return CreateKeyResponse(
        key_id=row["id"],
        name=row["name"],
        key_prefix=row["key_prefix"],
        org_role=row["org_role"],
        is_active=row["is_active"],
        scope=row.get("scope"),
        created_at=_fmt_dt(row["created_at"]),
        expires_at=_fmt_dt(row.get("expires_at")),
        last_used_at=_fmt_dt(row.get("last_used_at")),
        api_key=raw_key,
    )


@router.get(
    "",
    response_model=KeyListResponse,
    summary="List API keys for the caller's org",
)
async def list_api_keys(
    user: OrgUser = Depends(require_org_admin),
    _: None = Depends(_require_platform_db),
) -> KeyListResponse:
    """Return metadata for all keys belonging to the caller's org. Raw keys are NEVER returned."""
    pool = get_platform_db()
    repo = OrgApiKeyRepository(pool)
    rows = await repo.list_by_org(user.org_id)

    keys = [
        KeyOut(
            key_id=r["id"],
            name=r["name"],
            key_prefix=r["key_prefix"],
            org_role=r["org_role"],
            is_active=r["is_active"],
            scope=r.get("scope"),
            created_at=_fmt_dt(r["created_at"]),
            expires_at=_fmt_dt(r.get("expires_at")),
            last_used_at=_fmt_dt(r.get("last_used_at")),
        )
        for r in rows
    ]
    return KeyListResponse(keys=keys)


@router.delete(
    "/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke an API key",
)
async def revoke_api_key(
    key_id: str,
    user: OrgUser = Depends(require_org_admin),
    _: None = Depends(_require_platform_db),
) -> None:
    """Revoke a key by ID. Revoked keys can no longer authenticate."""
    pool = get_platform_db()
    repo = OrgApiKeyRepository(pool)

    # Security: ensure the key belongs to the caller's org
    rows = await repo.list_by_org(user.org_id)
    if not any(r["id"] == key_id for r in rows):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Key not found",
        )

    revoked = await repo.revoke(key_id)
    if not revoked:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Key not found or already revoked",
        )

    logger.info("Revoked API key %s for org %s by user %s", key_id, user.org_id, user.user_id)
