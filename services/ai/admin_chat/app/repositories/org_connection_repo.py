"""
OrgConnectionRepository – raw asyncpg CRUD for org_db_connections and
query_audit_log.

All methods accept a ``pool`` parameter (asyncpg.Pool) so they can be used
both with the global pool and in tests with a test pool.

Credential handling
───────────────────
• This repository ONLY writes / reads the encrypted ciphertext columns.
• It never decrypts anything; decryption happens in the route handlers via
  CredentialCrypto after the raw row is fetched.
• The ``decrypted_*`` fields in OrgConnectionOut are populated at the router
  layer, not here.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger("hiva.org_repo")


class OrgConnectionRepository:
    """
    CRUD operations against org_db_connections and query_audit_log.

    Instantiate per-request or as a shared singleton (stateless – no caches).
    """

    def __init__(self, pool):  # asyncpg.Pool
        self._pool = pool

    # ── Create ────────────────────────────────────────────────────────────────

    async def create(
        self,
        *,
        org_id: str,
        display_name: str,
        db_type: str,
        host_encrypted: str,
        port: int,
        database_name_encrypted: str,
        username_encrypted: str,
        encrypted_password: str,
        encryption_key_id: str,
        ssl_mode: str = "require",
        ssl_ca_cert_encrypted: Optional[str] = None,
        extra_options: Optional[Dict[str, Any]] = None,
        is_primary: bool = False,
        created_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        conn_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)

        # If this will be primary, clear existing primary for org first
        if is_primary:
            await self._clear_primary(org_id)

        async with self._pool.acquire() as db:
            row = await db.fetchrow(
                """
                INSERT INTO org_db_connections (
                    id, org_id, display_name, db_type,
                    host_encrypted, port,
                    database_name_encrypted, username_encrypted, encrypted_password,
                    encryption_key_id, ssl_mode, ssl_ca_cert_encrypted,
                    extra_options, is_primary, status,
                    created_by, created_at, updated_at
                ) VALUES (
                    $1,$2,$3,$4,
                    $5,$6,
                    $7,$8,$9,
                    $10,$11,$12,
                    $13,$14,'testing',
                    $15,$16,$16
                )
                RETURNING *
                """,
                conn_id, org_id, display_name, db_type,
                host_encrypted, port,
                database_name_encrypted, username_encrypted, encrypted_password,
                encryption_key_id, ssl_mode, ssl_ca_cert_encrypted,
                json.dumps(extra_options) if extra_options else None,
                is_primary,
                created_by, now,
            )
        return dict(row)

    # ── Read ──────────────────────────────────────────────────────────────────

    async def list_by_org(self, org_id: str) -> List[Dict[str, Any]]:
        """Return visible (non-hidden, non-revoked) connections for an org."""
        async with self._pool.acquire() as db:
            rows = await db.fetch(
                """
                SELECT * FROM org_db_connections
                WHERE org_id = $1
                  AND status <> 'revoked'
                  AND (is_hidden = FALSE OR is_hidden IS NULL)
                ORDER BY is_primary DESC, created_at DESC
                """,
                org_id,
            )
        return [dict(r) for r in rows]

    async def list_all_active_for_monitoring(self) -> List[Dict[str, Any]]:
        """
        Return ALL active connections (including hidden) for health monitoring.
        Excludes 'revoked' but includes hidden legacy connections.
        """
        async with self._pool.acquire() as db:
            rows = await db.fetch(
                """
                SELECT * FROM org_db_connections
                WHERE status <> 'revoked'
                ORDER BY org_id, created_at DESC
                """
            )
        return [dict(r) for r in rows]

    async def get_org_config(self, org_id: str) -> Optional[Dict[str, Any]]:
        """Return the org row (rate limits, tier) or None if not found."""
        async with self._pool.acquire() as db:
            row = await db.fetchrow(
                "SELECT * FROM orgs WHERE id = $1",
                org_id,
            )
        return dict(row) if row else None

    async def upsert_org(
        self,
        org_id: str,
        *,
        name: str = "",
        tier: str = "standard",
        chat_rate_limit: int = 60,
        insight_rate_limit: int = 20,
    ) -> Dict[str, Any]:
        """Insert or update an org row (used during onboarding / migration)."""
        async with self._pool.acquire() as db:
            row = await db.fetchrow(
                """
                INSERT INTO orgs (id, name, tier, chat_rate_limit_per_hour, insight_rate_limit_per_hour)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (id) DO UPDATE
                  SET name = EXCLUDED.name,
                      tier = EXCLUDED.tier,
                      chat_rate_limit_per_hour    = EXCLUDED.chat_rate_limit_per_hour,
                      insight_rate_limit_per_hour = EXCLUDED.insight_rate_limit_per_hour
                RETURNING *
                """,
                org_id, name, tier, chat_rate_limit, insight_rate_limit,
            )
        return dict(row)

    async def get_by_id(
        self, conn_id: str, org_id: str
    ) -> Optional[Dict[str, Any]]:
        async with self._pool.acquire() as db:
            row = await db.fetchrow(
                """
                SELECT * FROM org_db_connections
                WHERE id = $1 AND org_id = $2 AND status <> 'revoked'
                """,
                conn_id, org_id,
            )
        return dict(row) if row else None

    async def get_primary(self, org_id: str) -> Optional[Dict[str, Any]]:
        """Return the active primary connection for an org, or None."""
        async with self._pool.acquire() as db:
            row = await db.fetchrow(
                """
                SELECT * FROM org_db_connections
                WHERE org_id = $1 AND is_primary = TRUE AND status = 'active'
                LIMIT 1
                """,
                org_id,
            )
        return dict(row) if row else None

    # ── Update ────────────────────────────────────────────────────────────────

    async def update(
        self,
        conn_id: str,
        org_id: str,
        **kwargs: Any,
    ) -> Optional[Dict[str, Any]]:
        """
        Partial update.  Only provided kwargs are set.
        Caller is responsible for passing encrypted values for credential fields.

        Supported kwargs:
          display_name, ssl_mode, ssl_ca_cert_encrypted, extra_options,
          is_primary, status, last_tested_at, last_test_error,
          schema_snapshot_at,
          # Full credential rotation (all four required together):
          host_encrypted, database_name_encrypted, username_encrypted,
          encrypted_password, encryption_key_id
        """
        if not kwargs:
            return await self.get_by_id(conn_id, org_id)

        if kwargs.get("is_primary"):
            await self._clear_primary(org_id)

        # Build SET clause dynamically (safe – keys are from caller code, not user input)
        _col_map = {
            "display_name":              "display_name",
            "ssl_mode":                  "ssl_mode",
            "ssl_ca_cert_encrypted":     "ssl_ca_cert_encrypted",
            "extra_options":             "extra_options",
            "is_primary":                "is_primary",
            "status":                    "status",
            "last_tested_at":            "last_tested_at",
            "last_test_error":           "last_test_error",
            "schema_snapshot_at":        "schema_snapshot_at",
            "is_hidden":                 "is_hidden",
            "consecutive_test_failures": "consecutive_test_failures",
            "host_encrypted":            "host_encrypted",
            "database_name_encrypted":   "database_name_encrypted",
            "username_encrypted":        "username_encrypted",
            "encrypted_password":        "encrypted_password",
            "encryption_key_id":         "encryption_key_id",
        }

        set_parts = []
        values = []
        idx = 1
        for key, val in kwargs.items():
            col = _col_map.get(key)
            if not col:
                continue
            if key == "extra_options" and isinstance(val, dict):
                val = json.dumps(val)
            set_parts.append(f"{col} = ${idx}")
            values.append(val)
            idx += 1

        if not set_parts:
            return await self.get_by_id(conn_id, org_id)

        # Always bump updated_at
        set_parts.append(f"updated_at = ${idx}")
        values.append(datetime.now(timezone.utc))
        idx += 1

        values += [conn_id, org_id]
        sql = (
            f"UPDATE org_db_connections "
            f"SET {', '.join(set_parts)} "
            f"WHERE id = ${idx} AND org_id = ${idx+1} "
            f"RETURNING *"
        )

        async with self._pool.acquire() as db:
            row = await db.fetchrow(sql, *values)
        return dict(row) if row else None

    async def update_test_result(
        self,
        conn_id: str,
        org_id: str,
        success: bool,
        error: Optional[str],
    ) -> None:
        """Fast-path update for test results (user-triggered tests)."""
        now = datetime.now(timezone.utc)
        status = "active" if success else "error"
        await self.update(
            conn_id, org_id,
            status=status,
            last_tested_at=now,
            last_test_error=None if success else (error or "Unknown error"),
        )

    async def update_health_check(
        self,
        conn_id: str,
        success: bool,
        error: Optional[str],
        failure_threshold: int = 3,
    ) -> Dict[str, Any]:
        """
        Update consecutive_test_failures and status after a background health check.

        On success: reset consecutive_test_failures to 0, set status='active'.
        On failure: increment consecutive_test_failures.
                    If >= failure_threshold: set status='error'.
        Returns the updated row.
        """
        now = datetime.now(timezone.utc)
        async with self._pool.acquire() as db:
            if success:
                row = await db.fetchrow(
                    """
                    UPDATE org_db_connections
                    SET status = 'active',
                        last_tested_at = $1,
                        last_test_error = NULL,
                        consecutive_test_failures = 0,
                        updated_at = $1
                    WHERE id = $2
                    RETURNING *
                    """,
                    now, conn_id,
                )
            else:
                row = await db.fetchrow(
                    """
                    UPDATE org_db_connections
                    SET last_tested_at = $1,
                        last_test_error = $2,
                        consecutive_test_failures = consecutive_test_failures + 1,
                        status = CASE
                            WHEN consecutive_test_failures + 1 >= $3 THEN 'error'
                            ELSE status
                        END,
                        updated_at = $1
                    WHERE id = $4
                    RETURNING *
                    """,
                    now, error or "Unknown error", failure_threshold, conn_id,
                )
        return dict(row) if row else {}

    # ── Delete (soft revoke) ──────────────────────────────────────────────────

    async def delete(self, conn_id: str, org_id: str) -> bool:
        """
        Soft-delete by setting status='revoked'.
        Returns True if a row was affected, False if not found.
        """
        async with self._pool.acquire() as db:
            result = await db.execute(
                """
                UPDATE org_db_connections
                SET status = 'revoked', updated_at = NOW()
                WHERE id = $1 AND org_id = $2 AND status <> 'revoked'
                """,
                conn_id, org_id,
            )
        # asyncpg execute() returns "UPDATE n"
        return result.split()[-1] != "0"

    # ── Private helpers ───────────────────────────────────────────────────────

    async def _clear_primary(self, org_id: str) -> None:
        """Remove the primary flag from all existing connections for an org."""
        async with self._pool.acquire() as db:
            await db.execute(
                "UPDATE org_db_connections SET is_primary = FALSE "
                "WHERE org_id = $1 AND is_primary = TRUE",
                org_id,
            )


# ── Audit log ─────────────────────────────────────────────────────────────────

class QueryAuditRepository:
    """
    Append-only writer for query_audit_log.
    Uses SHA-256 hash chaining for tamper evidence.
    """

    def __init__(self, pool):  # asyncpg.Pool
        self._pool = pool
        self._last_hash: str = "0" * 64  # genesis hash

    async def log(
        self,
        *,
        org_id: str,
        conn_id: Optional[str],
        user_id: Optional[str],
        nl_query: Optional[str],
        generated_sql: Optional[str],
        row_count_returned: Optional[int],
        execution_ms: Optional[int],
        was_blocked: bool,
        block_reason: Optional[str],
        client_ip: Optional[str],
    ) -> str:
        """
        Append one audit row.  Returns the query_id UUID string.
        PHI is never logged here – only the NL query text (no result data).
        """
        query_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)

        # Hash chain
        payload = json.dumps(
            {
                "query_id": query_id,
                "org_id": org_id,
                "user_id": user_id,
                "nl_query": nl_query,
                "generated_sql": generated_sql,
                "was_blocked": was_blocked,
                "created_at": now.isoformat(),
                "previous_hash": self._last_hash,
            },
            sort_keys=True,
        )
        entry_hash = hashlib.sha256(payload.encode()).hexdigest()
        previous_hash = self._last_hash
        self._last_hash = entry_hash

        try:
            async with self._pool.acquire() as db:
                await db.execute(
                    """
                    INSERT INTO query_audit_log (
                        query_id, org_id, conn_id, user_id,
                        nl_query, generated_sql,
                        row_count_returned, execution_ms,
                        was_blocked, block_reason, client_ip,
                        created_at, entry_hash, previous_hash
                    ) VALUES (
                        $1,$2,$3,$4,
                        $5,$6,
                        $7,$8,
                        $9,$10,$11,
                        $12,$13,$14
                    )
                    """,
                    query_id, org_id, conn_id, user_id,
                    nl_query, generated_sql,
                    row_count_returned, execution_ms,
                    was_blocked, block_reason, client_ip,
                    now, entry_hash, previous_hash,
                )
        except Exception as exc:
            # Audit failures must never crash the main request
            logger.error("Audit log write failed: %s", exc)

        return query_id
