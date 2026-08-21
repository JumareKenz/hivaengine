"""Repository for org_api_keys table."""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from typing import Any, Dict, List, Optional

import asyncpg

logger = logging.getLogger("hiva.org_api_key_repo")

_PREFIX = "hiva-org-"

# The two product surfaces a scoped org API key can be restricted to — "hivalink" covers both
# /api/v2/platform/* (require_platform_api_key) and /api/v1/agency/* (require_org_member_scoped/
# require_org_admin_scoped in app/api/v1/agency/auth.py), since both expose the same underlying
# universal_nl2sql engine under two different route prefixes. "dhis2" covers /api/v1/portal/*'s
# DHIS2-specific routes (dhis2.py, nlq.py, connections.py, chat_sessions.py, report_builder.py).
# A plain tuple, not a DB enum, so a third surface later is a one-line change.
API_KEY_SCOPES: tuple[str, ...] = ("hivalink", "dhis2")


def generate_key() -> tuple[str, str, str]:
    """Return (raw_key, key_hash, key_prefix). Raw key is shown once; never stored.

    Uses secrets.token_bytes (Python's CSPRNG, backed by os.urandom on Linux)
    to generate 32 bytes (256 bits) of entropy, matching crypto.randomBytes(32).
    """
    raw = _PREFIX + secrets.token_hex(32)  # 32 bytes → 64 hex chars = 256 bits entropy
    key_hash = hashlib.sha256(raw.encode()).hexdigest()
    key_prefix = raw[:16]
    return raw, key_hash, key_prefix


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


class OrgApiKeyRepository:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def create(
        self,
        org_id: str,
        name: str,
        key_hash: str,
        key_prefix: str,
        org_role: str = "org_admin",
        created_by: Optional[str] = None,
        expires_at: Optional[Any] = None,
        scope: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """scope=None (the default) is unrestricted — every key created before this parameter
        existed keeps working against every surface, unchanged. Pass a subset of
        API_KEY_SCOPES to restrict a key to specific product(s)."""
        if scope is not None:
            unknown = sorted(set(scope) - set(API_KEY_SCOPES))
            if unknown:
                raise ValueError(f"Unknown scope(s) {unknown}; must be a subset of {list(API_KEY_SCOPES)}")

        key_id = str(uuid.uuid4())
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO org_api_keys
                    (id, org_id, name, key_hash, key_prefix, org_role, created_by, expires_at, scope)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                RETURNING *
                """,
                key_id, org_id, name, key_hash, key_prefix, org_role, created_by, expires_at, scope,
            )
        return dict(row)

    async def get_by_hash(self, key_hash: str) -> Optional[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT * FROM org_api_keys
                WHERE key_hash = $1
                  AND is_active = TRUE
                  AND (expires_at IS NULL OR expires_at > NOW())
                """,
                key_hash,
            )
        return dict(row) if row else None

    async def list_by_org(self, org_id: str) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM org_api_keys WHERE org_id = $1 ORDER BY created_at DESC",
                org_id,
            )
        return [dict(r) for r in rows]

    async def revoke(self, key_id: str) -> bool:
        async with self._pool.acquire() as conn:
            result = await conn.execute(
                "UPDATE org_api_keys SET is_active = FALSE WHERE id = $1 AND is_active = TRUE",
                key_id,
            )
        return result == "UPDATE 1"

    async def revoke_all_for_org(self, org_id: str) -> int:
        """Revoke every active key for an org. Returns count revoked."""
        async with self._pool.acquire() as conn:
            result = await conn.execute(
                "UPDATE org_api_keys SET is_active = FALSE WHERE org_id = $1 AND is_active = TRUE",
                org_id,
            )
        return int(result.split()[-1])

    async def touch_last_used(self, key_id: str) -> None:
        """Fire-and-forget last_used_at update — errors are swallowed."""
        try:
            async with self._pool.acquire() as conn:
                await conn.execute(
                    "UPDATE org_api_keys SET last_used_at = NOW() WHERE id = $1",
                    key_id,
                )
        except Exception as exc:
            logger.debug("touch_last_used failed for key %s: %s", key_id, exc)
