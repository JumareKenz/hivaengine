"""
SyncedConnectionRepository — asyncpg CRUD for synced_connections.

``synced_connections`` mirrors metadata (never credentials) for org DB
connections whose source of truth lives in Port 8400.  Port 8001 uses this
table to track schema crawl state and Schema Sage onboarding status.

Shadow rows in org_db_connections
──────────────────────────────────
Port 8001's org_schema_cache table has a FK to org_db_connections(id).  For
synced connections that FK must be satisfied.  This repo therefore also
maintains a minimal "shadow" row in org_db_connections for each synced
connection.  The shadow row has:
  • Placeholder empty strings for all encrypted fields (never decrypted).
  • encryption_key_id = 'synced' (sentinel value detected by DynamicConnectionManager
    to skip local decryption and fetch creds from Port 8400 instead).
  • status = 'active' (mirrors the synced connection's status).
All other fields match what Port 8400 reports in the sync event.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger("hiva.synced_repo")


class SyncedConnectionRepository:
    """CRUD for synced_connections + shadow rows in org_db_connections."""

    def __init__(self, pool):  # asyncpg.Pool
        self._pool = pool

    # ── Upsert ────────────────────────────────────────────────────────────────

    async def upsert(
        self,
        *,
        connection_id: str,
        org_id: str,
        db_type: str,
        display_name: Optional[str],
        is_primary: bool,
        is_active: bool,
    ) -> None:
        """
        Insert or update the synced_connections row.
        Also upserts a shadow row in org_db_connections.
        """
        now = datetime.now(timezone.utc)
        async with self._pool.acquire() as db:
            # synced_connections upsert
            await db.execute(
                """
                INSERT INTO synced_connections
                    (connection_id, org_id, db_type, display_name, is_primary,
                     is_active, last_sync_at, created_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $7)
                ON CONFLICT (connection_id) DO UPDATE SET
                    org_id        = EXCLUDED.org_id,
                    db_type       = EXCLUDED.db_type,
                    display_name  = EXCLUDED.display_name,
                    is_primary    = EXCLUDED.is_primary,
                    is_active     = EXCLUDED.is_active,
                    last_sync_at  = EXCLUDED.last_sync_at
                """,
                connection_id, org_id, db_type, display_name or "",
                is_primary, is_active, now,
            )

            # Shadow row in org_db_connections (satisfies FK from org_schema_cache)
            await db.execute(
                """
                INSERT INTO org_db_connections
                    (id, org_id, display_name, db_type,
                     host_encrypted, port, database_name_encrypted,
                     username_encrypted, encrypted_password,
                     encryption_key_id, status, created_at, updated_at)
                VALUES ($1, $2, $3, $4, '', 0, '', '', '', 'synced', 'active', $5, $5)
                ON CONFLICT (id) DO UPDATE SET
                    display_name       = EXCLUDED.display_name,
                    db_type            = EXCLUDED.db_type,
                    status             = 'active',
                    updated_at         = EXCLUDED.updated_at
                """,
                connection_id, org_id, display_name or "", db_type, now,
            )

        logger.debug("Upserted synced connection: conn_id=%s org=%s", connection_id, org_id)

    # ── Revoke ────────────────────────────────────────────────────────────────

    async def revoke(self, connection_id: str) -> None:
        """Mark synced and shadow rows as inactive/revoked."""
        async with self._pool.acquire() as db:
            await db.execute(
                "UPDATE synced_connections SET is_active = FALSE, last_sync_at = NOW() "
                "WHERE connection_id = $1",
                connection_id,
            )
            await db.execute(
                "UPDATE org_db_connections SET status = 'revoked', updated_at = NOW() "
                "WHERE id = $1 AND encryption_key_id = 'synced'",
                connection_id,
            )
        logger.info("Synced connection revoked: conn_id=%s", connection_id)

    # ── Schema status ─────────────────────────────────────────────────────────

    async def update_schema_status(
        self,
        connection_id: str,
        status: str,
        error: Optional[str] = None,
    ) -> None:
        """Update schema_status (and optionally last_crawl_error)."""
        now = datetime.now(timezone.utc)
        if status == "crawled":
            async with self._pool.acquire() as db:
                await db.execute(
                    "UPDATE synced_connections SET schema_status = $1, "
                    "schema_crawled_at = $2, last_crawl_error = NULL "
                    "WHERE connection_id = $3",
                    status, now, connection_id,
                )
        else:
            async with self._pool.acquire() as db:
                await db.execute(
                    "UPDATE synced_connections SET schema_status = $1, "
                    "last_crawl_error = $2 "
                    "WHERE connection_id = $3",
                    status, error, connection_id,
                )

    # ── Sage status ───────────────────────────────────────────────────────────

    async def update_sage_status(self, connection_id: str, status: str) -> None:
        async with self._pool.acquire() as db:
            await db.execute(
                "UPDATE synced_connections SET sage_onboarding_status = $1 "
                "WHERE connection_id = $2",
                status, connection_id,
            )

    # ── Queries ───────────────────────────────────────────────────────────────

    async def get(self, connection_id: str) -> Optional[Dict[str, Any]]:
        async with self._pool.acquire() as db:
            row = await db.fetchrow(
                "SELECT * FROM synced_connections WHERE connection_id = $1",
                connection_id,
            )
        return dict(row) if row else None

    async def get_primary(self, org_id: str) -> Optional[Dict[str, Any]]:
        """Return the active primary synced connection for an org, or None."""
        async with self._pool.acquire() as db:
            row = await db.fetchrow(
                "SELECT * FROM synced_connections "
                "WHERE org_id = $1 AND is_primary = TRUE AND is_active = TRUE "
                "LIMIT 1",
                org_id,
            )
        return dict(row) if row else None

    async def list_active(self, org_id: str) -> List[Dict[str, Any]]:
        """All active synced connections for an org."""
        async with self._pool.acquire() as db:
            rows = await db.fetch(
                "SELECT * FROM synced_connections "
                "WHERE org_id = $1 AND is_active = TRUE "
                "ORDER BY is_primary DESC, created_at DESC",
                org_id,
            )
        return [dict(r) for r in rows]

    async def list_pending_crawls(self) -> List[Dict[str, Any]]:
        """
        All active connections whose schema hasn't been successfully crawled.
        Used by the startup recovery sweep.
        """
        async with self._pool.acquire() as db:
            rows = await db.fetch(
                "SELECT * FROM synced_connections "
                "WHERE is_active = TRUE "
                "  AND schema_status IN ('pending', 'crawling', 'failed', 'stale')"
            )
        return [dict(r) for r in rows]

    async def list_pending_sage(self) -> List[Dict[str, Any]]:
        """All connections with pending Schema Sage onboarding."""
        async with self._pool.acquire() as db:
            rows = await db.fetch(
                "SELECT * FROM synced_connections "
                "WHERE sage_onboarding_status <> 'complete' AND is_active = TRUE"
            )
        return [dict(r) for r in rows]
