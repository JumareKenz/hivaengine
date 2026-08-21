"""
Per-org MySQL pool manager for HivaTrace (claims vetting) — this service's own analogue of
admin_chat's DynamicConnectionManager (services/ai/admin_chat/app/core/connection_manager.py),
deliberately narrower: MySQL-only, since that's all a HIP claims database ever is. Unlike
HivaLink's cross-service setup, no credential sync/bridge is needed here — chatbot_platform
already owns org_db_connections and its own CredentialCrypto directly (see connections.py's
purpose-scoped _emit gating for why 'vetting'-purpose connections are never synced to admin_chat
at all — it has no use for them and no way to disambiguate two simultaneous primaries).

Design mirrors admin_chat's proven pattern: pools built lazily on first use, cached per
connection_id, idle-evicted by a background task. Read-only enforced at the MySQL session level
(init_command) since vetting is read-only by design, not just by convention.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Dict, Optional

import aiomysql
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.credential_crypto import _zero_bytes, get_crypto
from app.models.connection import OrgDbConnection

logger = logging.getLogger("hiva.hip_pool_manager")

_DEFAULT_IDLE_TIMEOUT = 300
_POOL_MIN = 1
_POOL_MAX = 5


class NoVettingConnectionConfigured(Exception):
    """Raised when an org has no active 'vetting'-purpose connection (or the requested
    connection_id doesn't resolve to one it owns). Callers should turn this into a clean 422
    pointing at POST /agency/connections (purpose='vetting'), not an opaque failure."""


class HipPoolManager:
    """Per-org lazy connection pool registry with idle eviction. One instance for the process
    (see get_hip_pool_manager below) — not per-request."""

    def __init__(self, idle_timeout: int = _DEFAULT_IDLE_TIMEOUT):
        self._idle_timeout = idle_timeout
        self._registry: Dict[str, aiomysql.Pool] = {}
        self._last_used: Dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def get_pool_for_org(
        self,
        org_id: uuid.UUID,
        db: AsyncSession,
        connection_id: Optional[uuid.UUID] = None,
    ) -> aiomysql.Pool:
        """Resolve this org's vetting connection and return its (lazily built, cached) pool.

        connection_id, if given, must belong to this org and be a 'vetting'-purpose, active
        connection — otherwise treated the same as "none configured". If omitted, resolves the
        org's primary vetting connection.
        """
        row = await self._resolve_connection_row(org_id, db, connection_id)
        if row is None:
            raise NoVettingConnectionConfigured(str(org_id))
        return await self._get_or_build_pool(row)

    async def _resolve_connection_row(
        self,
        org_id: uuid.UUID,
        db: AsyncSession,
        connection_id: Optional[uuid.UUID],
    ) -> Optional[OrgDbConnection]:
        conditions = [
            OrgDbConnection.org_id == org_id,
            OrgDbConnection.purpose == "vetting",
            OrgDbConnection.status == "active",
        ]
        if connection_id is not None:
            conditions.append(OrgDbConnection.id == connection_id)
        else:
            conditions.append(OrgDbConnection.is_primary.is_(True))

        result = await db.execute(select(OrgDbConnection).where(and_(*conditions)))
        return result.scalar_one_or_none()

    async def _get_or_build_pool(self, row: OrgDbConnection) -> aiomysql.Pool:
        conn_id = str(row.id)
        async with self._lock:
            pool = self._registry.get(conn_id)
            if pool is not None:
                self._last_used[conn_id] = time.monotonic()
                return pool

            pool = await self._build_pool(row)
            self._registry[conn_id] = pool
            self._last_used[conn_id] = time.monotonic()
            logger.info("HIP pool created: connection_id=%s org_id=%s", conn_id, row.org_id)
            return pool

    async def _build_pool(self, row: OrgDbConnection) -> aiomysql.Pool:
        crypto = get_crypto()
        dek = crypto.unwrap_dek(row.encryption_key_id, str(row.org_id))
        try:
            plain = crypto.decrypt_connection(
                {
                    "host": row.host_encrypted,
                    "database_name": row.database_name_encrypted,
                    "username": row.username_encrypted,
                    "password": row.encrypted_password,
                },
                dek,
            )
        finally:
            _zero_bytes(dek)

        return await aiomysql.create_pool(
            host=plain["host"],
            port=row.port,
            user=plain["username"],
            password=plain["password"],
            db=plain["database_name"],
            minsize=_POOL_MIN,
            maxsize=_POOL_MAX,
            autocommit=True,
            connect_timeout=10,
            init_command="SET SESSION TRANSACTION READ ONLY",
            pool_recycle=3600,
        )

    async def evict_pool(self, connection_id: str) -> None:
        """Close and remove a pool (credential rotation, deletion, idle eviction)."""
        async with self._lock:
            pool = self._registry.pop(connection_id, None)
            self._last_used.pop(connection_id, None)
        if pool is not None:
            pool.close()
            await pool.wait_closed()
            logger.info("HIP pool evicted: connection_id=%s", connection_id)

    async def evict_idle_pools(self) -> int:
        """Close all pools idle longer than idle_timeout. Returns count evicted."""
        now = time.monotonic()
        stale = [cid for cid, last in self._last_used.items() if now - last > self._idle_timeout]
        for cid in stale:
            await self.evict_pool(cid)
        if stale:
            logger.info("Evicted %d idle HIP pools: %s", len(stale), stale)
        return len(stale)

    async def evict_all(self) -> None:
        """Close every pool. Called on application shutdown."""
        for conn_id in list(self._registry.keys()):
            await self.evict_pool(conn_id)


_manager: Optional[HipPoolManager] = None


def get_hip_pool_manager() -> HipPoolManager:
    global _manager
    if _manager is None:
        _manager = HipPoolManager()
    return _manager


async def evict_idle_hip_pools_loop(interval_seconds: int = 60) -> None:
    """Background task — same shape as event_emitter.py's run_event_retry_loop; started from
    main.py's lifespan the same way."""
    manager = get_hip_pool_manager()
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            await manager.evict_idle_pools()
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.error("HIP pool idle-eviction loop error: %s", exc)
