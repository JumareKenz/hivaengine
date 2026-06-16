"""
Dynamic per-org database connection pool manager.

Design
──────
• One asyncpg / aiomysql pool per ``conn_id`` (org DB connection record).
• Pools are created lazily on first use (cold-start safe).
• Idle pools (unused for > IDLE_TIMEOUT seconds) are evicted by a background
  task started in the FastAPI lifespan.
• Read-only mode is enforced at session level for every new connection:
    MySQL:    SET SESSION TRANSACTION READ ONLY
    Postgres: default_transaction_read_only = on  (server_settings)
• Credentials are decrypted in memory only for the duration of pool
  construction, then zeroed.  Python str internment limits zeroing of the
  plaintext password string; pools are built in an isolated helper scope to
  minimise the window.

Thread / async safety
─────────────────────
The registry uses asyncio.Lock so concurrent coroutines do not race on
pool creation.  All public methods are async.

Singleton
─────────
  init_connection_manager(crypto)   ← call once in FastAPI lifespan
  get_connection_manager()          ← inject in route handlers
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator, Dict, Optional, Tuple

import aiomysql
import asyncpg
from urllib.parse import quote_plus as _quote_plus

from .credential_crypto import CredentialCrypto, _zero_bytes

# SQLite support (for fast integration tests and lightweight deployments)
try:
    import aiosqlite
except ImportError:
    aiosqlite = None  # type: ignore

logger = logging.getLogger("hiva.conn_manager")

# Seconds without activity before a pool is evicted from the registry
_DEFAULT_IDLE_TIMEOUT = 300
# Per-pool limits (kept small so customer DBs aren't overwhelmed)
_POOL_MIN = 1
_POOL_MAX = 5
# Query / statement timeout (ms for MySQL, ms for Postgres via server_settings)
_STMT_TIMEOUT_MS = 30_000


# ── Pool type alias ────────────────────────────────────────────────────────────

# Registry entry: (pool_object, db_type_string)
_PoolEntry = Tuple[Any, str]


class _SQLitePool:
    """Minimal pool-like wrapper around a single aiosqlite connection."""

    def __init__(self, database_name: str):
        self.database_name = database_name
        self._conn: Optional[Any] = None

    async def _ensure_conn(self) -> Any:
        if self._conn is None:
            if aiosqlite is None:
                raise RuntimeError("aiosqlite is not installed")
            self._conn = await aiosqlite.connect(self.database_name)
            await self._conn.execute("PRAGMA journal_mode=WAL")
            await self._conn.execute("PRAGMA foreign_keys=ON")
        return self._conn

    def acquire(self) -> Any:
        # Return an async context manager; caller must await __aenter__
        return _SQLiteAcquireCtx(self)

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    def close_nowait(self) -> None:
        # Best-effort synchronous close for eviction paths
        if self._conn is not None:
            try:
                asyncio.create_task(self._conn.close())
            except Exception:
                pass
            self._conn = None


class _SQLiteAcquireCtx:
    """Async-context-manager that lazily connects on first enter."""

    def __init__(self, pool: _SQLitePool):
        self._pool = pool

    async def __aenter__(self) -> Any:
        return await self._pool._ensure_conn()

    async def __aexit__(self, *args: Any) -> None:
        pass  # Connection stays open for reuse


class _SQLiteConnCtx:
    """Async-context-manager wrapper that yields the same connection."""

    def __init__(self, conn: Any):
        self._conn = conn

    async def __aenter__(self) -> Any:
        return self._conn

    async def __aexit__(self, *args: Any) -> None:
        pass  # Connection stays open for reuse


class _MongoPool:
    """Minimal pool-like wrapper around a Motor AsyncIOMotorClient."""

    def __init__(self, uri: str, db_name: str):
        self._uri = uri
        self._db_name = db_name
        self._client: Optional[Any] = None

    async def _ensure_client(self) -> Any:
        if self._client is None:
            try:
                from motor.motor_asyncio import AsyncIOMotorClient
            except ImportError:
                raise RuntimeError(
                    "motor is required for MongoDB connections. "
                    "Install it: pip install motor"
                )
            self._client = AsyncIOMotorClient(
                self._uri,
                serverSelectionTimeoutMS=10_000,
                connectTimeoutMS=10_000,
                socketTimeoutMS=_STMT_TIMEOUT_MS,
            )
        return self._client

    def acquire(self) -> Any:
        return _MongoAcquireCtx(self)

    async def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def close_nowait(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None


class _MongoAcquireCtx:
    """Async context-manager that yields an AsyncIOMotorDatabase on enter."""

    def __init__(self, pool: _MongoPool):
        self._pool = pool

    async def __aenter__(self) -> Any:
        client = await self._pool._ensure_client()
        return client[self._pool._db_name]

    async def __aexit__(self, *args: Any) -> None:
        pass  # Client stays open for reuse


def _mongo_uri(host: str, port: int, db_name: str, username: str, password: str) -> str:
    """Build a percent-encoded MongoDB URI."""
    if username:
        return (
            f"mongodb://{_quote_plus(username)}:{_quote_plus(password)}"
            f"@{host}:{port}/{_quote_plus(db_name)}"
        )
    return f"mongodb://{host}:{port}/{_quote_plus(db_name)}"


class DynamicConnectionManager:
    """
    Per-org lazy connection pool registry with idle eviction.

    Parameters
    ──────────
    crypto            CredentialCrypto instance for DEK unwrapping.
    max_pools_per_org Maximum pools an org may hold simultaneously.
                      Oldest-idle pool is evicted when exceeded.
    idle_timeout      Seconds before an unused pool is closed.
    """

    def __init__(
        self,
        crypto: CredentialCrypto,
        max_pools_per_org: int = 3,
        idle_timeout: int = _DEFAULT_IDLE_TIMEOUT,
    ):
        self._crypto = crypto
        self._max_pools_per_org = max_pools_per_org
        self._idle_timeout = idle_timeout

        self._registry: Dict[str, _PoolEntry] = {}
        self._last_used: Dict[str, float] = {}
        self._org_conn_ids: Dict[str, list] = {}  # org_id → [conn_id, ...]
        self._lock: asyncio.Lock = asyncio.Lock()

    # ── Plaintext pool construction (synced connections from Port 8400) ─────────

    async def build_pool_from_plaintext(
        self,
        conn_id: str,
        db_type: str,
        host: str,
        port: int,
        database_name: str,
        username: str,
        password: str,
        org_id: str,
    ) -> None:
        """
        Pre-warm a pool for a synced connection using plaintext credentials
        fetched from Port 8400's /internal/connections/{id}/credentials endpoint.

        After this call, get_connection(conn_id, ...) will reuse the pool
        without attempting to decrypt any fields from conn_row.

        Should be called by the schema crawl worker immediately after receiving
        credentials, before calling schema discovery or pipeline execution.
        """
        async with self._lock:
            if conn_id in self._registry:
                return  # Pool already exists — idempotent

            await self._ensure_org_pool_limit(org_id, conn_id)

            try:
                if db_type == "mysql":
                    pool = await aiomysql.create_pool(
                        host=host,
                        port=port,
                        user=username,
                        password=password,
                        db=database_name,
                        minsize=_POOL_MIN,
                        maxsize=_POOL_MAX,
                        autocommit=False,
                        connect_timeout=10,
                        init_command="SET SESSION TRANSACTION READ ONLY",
                    )
                elif db_type == "postgresql":
                    pool = await asyncpg.create_pool(
                        host=host,
                        port=port,
                        user=username,
                        password=password,
                        database=database_name,
                        min_size=_POOL_MIN,
                        max_size=_POOL_MAX,
                        command_timeout=_STMT_TIMEOUT_MS / 1000,
                        server_settings={
                            "statement_timeout": str(_STMT_TIMEOUT_MS),
                            "default_transaction_read_only": "on",
                            "application_name": "hiva-org-query",
                        },
                    )
                elif db_type == "sqlite":
                    if aiosqlite is None:
                        raise RuntimeError("aiosqlite is not installed")
                    pool = _SQLitePool(database_name=database_name)
                elif db_type == "mongodb":
                    pool = _MongoPool(
                        uri=_mongo_uri(host, port, database_name, username, password),
                        db_name=database_name,
                    )
                else:
                    raise ValueError(f"Unsupported db_type for plaintext pool: {db_type!r}")
            except Exception as exc:
                raise ConnectionError(
                    f"Failed to build pool for synced conn {conn_id} "
                    f"(db_type={db_type}): {type(exc).__name__}"
                ) from exc

            self._registry[conn_id] = (pool, db_type)
            self._last_used[conn_id] = time.monotonic()
            self._org_conn_ids.setdefault(org_id, []).append(conn_id)
            logger.info("Plaintext pool created for synced conn_id=%s db_type=%s", conn_id, db_type)

    # ── Registry lookup (no credentials needed) ──────────────────────────────

    async def get_pool(self, conn_id: str) -> Optional[_PoolEntry]:
        """
        Return (pool, db_type) for conn_id if it is already cached in the
        registry, else None.  Caller can fall back to get_connection() to
        trigger lazy pool creation when None is returned.
        Thread-safe: acquires _lock briefly to read the registry.
        Updates last-used timestamp on a cache hit.
        """
        async with self._lock:
            entry = self._registry.get(conn_id)
            if entry is not None:
                self._last_used[conn_id] = time.monotonic()
            return entry

    # ── Synced connection pool (fetches creds from Port 8400 on demand) ──────

    async def _build_pool_synced(
        self, conn_row: Dict[str, Any], org_id: str
    ) -> _PoolEntry:
        """
        Build a pool for a connection whose credentials are stored on Port 8400.
        Called by _build_pool when encryption_key_id == 'synced'.

        Fetches plaintext credentials from Port 8400's internal endpoint,
        builds the pool, and discards the credentials.  Credentials are never
        assigned to instance variables.
        """
        import asyncio as _asyncio
        import httpx as _httpx

        conn_id = str(conn_row.get("id", ""))
        db_type = conn_row.get("db_type", "")

        try:
            from app.core.config import settings as _settings
            url = f"{_settings.PLATFORM_8400_INTERNAL_URL}/internal/connections/{conn_id}/credentials"
            headers = {}
            if _settings.INTERNAL_BRIDGE_SECRET:
                headers["X-Internal-Secret"] = _settings.INTERNAL_BRIDGE_SECRET

            for attempt in range(3):
                try:
                    async with _httpx.AsyncClient(timeout=10.0) as client:
                        resp = await client.get(url, headers=headers)
                    if resp.status_code == 200:
                        break
                    if resp.status_code == 404:
                        raise ConnectionError(
                            f"Synced connection {conn_id} not found on Port 8400"
                        )
                    raise ConnectionError(
                        f"Port 8400 returned {resp.status_code} for conn {conn_id}"
                    )
                except (_httpx.HTTPError, _httpx.TimeoutException) as exc:
                    if attempt == 2:
                        raise ConnectionError(
                            f"Could not reach Port 8400 for conn {conn_id} creds: "
                            f"{type(exc).__name__}"
                        ) from exc
                    await _asyncio.sleep(2 ** attempt)

            creds = resp.json()
        except ConnectionError:
            raise
        except Exception as exc:
            raise ConnectionError(
                f"Credential fetch failed for synced conn {conn_id}: {type(exc).__name__}"
            ) from exc

        host = creds["host"]
        port = int(creds["port"])
        db = creds["database_name"]
        user = creds["username"]
        pwd = creds["password"]

        try:
            if db_type == "mysql":
                pool = await aiomysql.create_pool(
                    host=host, port=port, user=user, password=pwd, db=db,
                    minsize=_POOL_MIN, maxsize=_POOL_MAX, autocommit=False,
                    connect_timeout=10,
                    init_command="SET SESSION TRANSACTION READ ONLY",
                )
            elif db_type == "postgresql":
                pool = await asyncpg.create_pool(
                    host=host, port=port, user=user, password=pwd, database=db,
                    min_size=_POOL_MIN, max_size=_POOL_MAX,
                    command_timeout=_STMT_TIMEOUT_MS / 1000,
                    server_settings={
                        "statement_timeout": str(_STMT_TIMEOUT_MS),
                        "default_transaction_read_only": "on",
                        "application_name": "hiva-org-query",
                    },
                )
            elif db_type == "sqlite":
                if aiosqlite is None:
                    raise RuntimeError("aiosqlite is not installed")
                pool = _SQLitePool(database_name=db)
            elif db_type == "mongodb":
                pool = _MongoPool(
                    uri=_mongo_uri(host, int(port), db, user, pwd),
                    db_name=db,
                )
            else:
                raise ValueError(f"Unsupported db_type for synced pool: {db_type!r}")
        except Exception as exc:
            raise ConnectionError(
                f"Failed to build synced pool for conn {conn_id} "
                f"(db_type={db_type}): {type(exc).__name__}"
            ) from exc

        logger.info("Synced pool created: conn_id=%s db_type=%s", conn_id, db_type)
        return pool, db_type

    # ── Pool construction ─────────────────────────────────────────────────────

    async def _build_pool(
        self, conn_row: Dict[str, Any], org_id: str
    ) -> _PoolEntry:
        """
        Decrypt credentials, create the pool, zero the DEK.
        Credentials live in local vars only; not assigned to self.

        For synced connections (encryption_key_id == 'synced'), credentials are
        fetched from Port 8400's internal endpoint instead of decrypting locally.
        """
        if conn_row.get("encryption_key_id") == "synced":
            return await self._build_pool_synced(conn_row, org_id)

        dek = self._crypto.unwrap_dek(conn_row["encryption_key_id"], org_id)
        try:
            plain = self._crypto.decrypt_connection(
                {
                    "host": conn_row["host_encrypted"],
                    "database_name": conn_row["database_name_encrypted"],
                    "username": conn_row["username_encrypted"],
                    "password": conn_row["encrypted_password"],
                },
                dek,
            )
        finally:
            _zero_bytes(dek)

        db_type = conn_row["db_type"]
        host = plain["host"]
        port = int(conn_row["port"])
        db = plain["database_name"]
        user = plain["username"]
        pwd = plain["password"]

        try:
            if db_type == "mysql":
                pool = await aiomysql.create_pool(
                    host=host,
                    port=port,
                    user=user,
                    password=pwd,
                    db=db,
                    minsize=_POOL_MIN,
                    maxsize=_POOL_MAX,
                    autocommit=False,
                    connect_timeout=10,
                    # Read-only at session level (Layer 2 of 3-layer read-only)
                    init_command="SET SESSION TRANSACTION READ ONLY",
                )
            elif db_type == "postgresql":
                pool = await asyncpg.create_pool(
                    host=host,
                    port=port,
                    user=user,
                    password=pwd,
                    database=db,
                    min_size=_POOL_MIN,
                    max_size=_POOL_MAX,
                    command_timeout=_STMT_TIMEOUT_MS / 1000,
                    server_settings={
                        "statement_timeout": str(_STMT_TIMEOUT_MS),
                        "default_transaction_read_only": "on",
                        "application_name": "hiva-org-query",
                    },
                )
            elif db_type == "sqlite":
                if aiosqlite is None:
                    raise RuntimeError(
                        "aiosqlite is required for SQLite connections; install it: pip install aiosqlite"
                    )
                pool = _SQLitePool(database_name=db)
            elif db_type == "mongodb":
                pool = _MongoPool(
                    uri=_mongo_uri(host, port, db, user, pwd),
                    db_name=db,
                )
            elif db_type in ("qdrant", "pgvector"):
                # Vector DB connections are handled via get_vector_client(), not pool
                raise ValueError(
                    f"db_type={db_type!r} is a vector database. "
                    f"Use get_vector_client() instead of get_connection()."
                )
            else:
                raise ValueError(f"Unsupported db_type: {db_type!r}")
        except Exception as exc:
            # Re-raise without credential details
            raise ConnectionError(
                f"Failed to build pool for conn {conn_row.get('id', '?')} "
                f"(db_type={db_type}): {type(exc).__name__}"
            ) from exc

        logger.info(
            "Pool created: conn_id=%s db_type=%s",
            conn_row.get("id"), db_type,
        )
        return pool, db_type

    # ── Lazy pool acquisition ─────────────────────────────────────────────────

    @asynccontextmanager
    async def get_connection(
        self,
        conn_id: str,
        conn_row: Dict[str, Any],
        org_id: str,
    ) -> AsyncGenerator[Tuple[Any, str], None]:
        """
        Async context manager that yields ``(connection, db_type)``.

        On first call for a given conn_id the pool is created lazily.
        Subsequent calls reuse the pooled connection.

        Usage::

            async with manager.get_connection(cid, row, org_id) as (conn, db_type):
                if db_type == "mysql":
                    async with conn.cursor() as cur:
                        await cur.execute("SELECT 1")
                else:
                    result = await conn.fetch("SELECT 1")
        """
        async with self._lock:
            if conn_id not in self._registry:
                await self._ensure_org_pool_limit(org_id, conn_id)
                pool, db_type = await self._build_pool(conn_row, org_id)
                self._registry[conn_id] = (pool, db_type)
                self._org_conn_ids.setdefault(org_id, []).append(conn_id)

            pool, db_type = self._registry[conn_id]
            self._last_used[conn_id] = time.monotonic()

        if db_type == "mysql":
            async with pool.acquire() as conn:
                yield conn, db_type
        else:
            async with pool.acquire() as conn:
                yield conn, db_type

    # ── Standalone connection test (no pool) ──────────────────────────────────

    async def test_connection(
        self,
        *,
        host: str,
        port: int,
        db_type: str,
        database_name: str,
        username: str,
        password: str,
        ssl_mode: str = "require",
    ) -> Dict[str, Any]:
        """
        Open a bare (non-pooled) connection, run SELECT 1 + VERSION query,
        immediately close.  Returns a dict matching ``TestResult`` schema.

        Credentials are NEVER logged in this method.
        """
        import time as _time

        t0 = _time.monotonic()
        result: Dict[str, Any] = {
            "success": False,
            "latency_ms": None,
            "message": "",
            "server_version": None,
            "tables_count": None,
        }

        try:
            if db_type == "mysql":
                conn = await asyncio.wait_for(
                    aiomysql.connect(
                        host=host,
                        port=port,
                        user=username,
                        password=password,
                        db=database_name,
                        connect_timeout=10,
                    ),
                    timeout=15,
                )
                try:
                    async with conn.cursor() as cur:
                        await cur.execute("SELECT VERSION()")
                        row = await cur.fetchone()
                        result["server_version"] = (
                            f"MySQL {row[0]}" if row else "MySQL (unknown version)"
                        )
                        await cur.execute(
                            "SELECT COUNT(*) FROM information_schema.tables "
                            "WHERE table_schema = DATABASE()"
                        )
                        count_row = await cur.fetchone()
                        result["tables_count"] = count_row[0] if count_row else 0
                finally:
                    conn.close()

            elif db_type == "postgresql":
                conn = await asyncio.wait_for(
                    asyncpg.connect(
                        host=host,
                        port=port,
                        user=username,
                        password=password,
                        database=database_name,
                        timeout=15,
                    ),
                    timeout=15,
                )
                try:
                    version = await conn.fetchval("SELECT version()")
                    result["server_version"] = str(version) if version else "PostgreSQL"
                    tables_count = await conn.fetchval(
                        "SELECT count(*)::int FROM information_schema.tables "
                        "WHERE table_schema NOT IN ('pg_catalog','information_schema')"
                    )
                    result["tables_count"] = tables_count or 0
                finally:
                    await conn.close()

            elif db_type == "sqlite":
                if aiosqlite is None:
                    result["message"] = "aiosqlite is not installed"
                    return result
                conn = await aiosqlite.connect(database_name)
                try:
                    await conn.execute("SELECT 1")
                    result["server_version"] = "SQLite 3"
                    cursor = await conn.execute(
                        "SELECT count(*) FROM sqlite_master WHERE type='table'"
                    )
                    row = await cursor.fetchone()
                    result["tables_count"] = row[0] if row else 0
                    await cursor.close()
                finally:
                    await conn.close()

            elif db_type == "mongodb":
                try:
                    from motor.motor_asyncio import AsyncIOMotorClient
                except ImportError:
                    result["message"] = "motor is not installed (pip install motor)"
                    return result
                uri = _mongo_uri(host, port, database_name, username, password)
                client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=10_000)
                try:
                    await asyncio.wait_for(
                        client.admin.command("ping"),
                        timeout=15,
                    )
                    server_info = await asyncio.wait_for(
                        client.server_info(),
                        timeout=15,
                    )
                    result["server_version"] = (
                        f"MongoDB {server_info.get('version', 'unknown')}"
                    )
                    db_obj = client[database_name]
                    collection_names = await asyncio.wait_for(
                        db_obj.list_collection_names(),
                        timeout=15,
                    )
                    result["tables_count"] = len(collection_names)
                finally:
                    client.close()

            else:
                result["message"] = f"Unsupported db_type: {db_type!r}"
                return result

            elapsed = int((time.monotonic() - t0) * 1000)
            result["success"] = True
            result["latency_ms"] = elapsed
            result["message"] = "Connection successful"

        except asyncio.TimeoutError:
            result["message"] = "Connection timed out (>15s)"
        except Exception as exc:
            # Sanitise: strip anything that might echo credentials back
            msg = str(exc)
            for secret in (password, username):
                if secret and secret in msg:
                    msg = msg.replace(secret, "***")
            result["message"] = msg

        if result["latency_ms"] is None:
            result["latency_ms"] = int((time.monotonic() - t0) * 1000)

        return result

    async def test_connection_by_row(
        self, conn_row: Dict[str, Any], org_id: str
    ) -> Dict[str, Any]:
        """
        Decrypt a stored connection row and run a test.  Zeros DEK after use.
        For synced connections (encryption_key_id=='synced'), credentials are
        fetched from Port 8400 instead of decrypted locally.
        """
        if conn_row.get("encryption_key_id") == "synced":
            # Fetch plaintext credentials from Port 8400
            import httpx as _httpx
            from app.core.config import settings as _settings
            conn_id = str(conn_row.get("id", ""))
            url = f"{_settings.PLATFORM_8400_INTERNAL_URL}/internal/connections/{conn_id}/credentials"
            headers = {}
            if _settings.INTERNAL_BRIDGE_SECRET:
                headers["X-Internal-Secret"] = _settings.INTERNAL_BRIDGE_SECRET
            async with _httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(url, headers=headers)
            if resp.status_code != 200:
                return {
                    "success": False,
                    "message": f"Port 8400 credential endpoint returned {resp.status_code}",
                    "latency_ms": 0,
                }
            creds = resp.json()
            return await self.test_connection(
                host=creds["host"],
                port=int(creds["port"]),
                db_type=conn_row["db_type"],
                database_name=creds["database_name"],
                username=creds["username"],
                password=creds["password"],
                ssl_mode=conn_row.get("ssl_mode", "require"),
            )

        dek = self._crypto.unwrap_dek(conn_row["encryption_key_id"], org_id)
        try:
            plain = self._crypto.decrypt_connection(
                {
                    "host": conn_row["host_encrypted"],
                    "database_name": conn_row["database_name_encrypted"],
                    "username": conn_row["username_encrypted"],
                    "password": conn_row["encrypted_password"],
                },
                dek,
            )
        finally:
            _zero_bytes(dek)

        return await self.test_connection(
            host=plain["host"],
            port=int(conn_row["port"]),
            db_type=conn_row["db_type"],
            database_name=plain["database_name"],
            username=plain["username"],
            password=plain["password"],
            ssl_mode=conn_row.get("ssl_mode", "require"),
        )

    # ── Pool eviction ─────────────────────────────────────────────────────────

    async def evict_pool(self, conn_id: str) -> None:
        """Close and remove a pool from the registry (credential rotation, deletion)."""
        async with self._lock:
            entry = self._registry.pop(conn_id, None)
            self._last_used.pop(conn_id, None)
            # Remove from org index
            for conn_ids in self._org_conn_ids.values():
                if conn_id in conn_ids:
                    conn_ids.remove(conn_id)

        if entry:
            pool, db_type = entry
            try:
                if db_type == "mysql":
                    pool.close()
                    await pool.wait_closed()
                else:
                    await pool.close()
            except Exception:
                pass
            logger.info("Pool evicted: conn_id=%s", conn_id)

    async def evict_idle_pools(self) -> int:
        """
        Close all pools that have been idle longer than ``idle_timeout``.
        Returns the number of pools evicted.  Called by the background task.
        """
        now = time.monotonic()
        to_evict = [
            cid
            for cid, last in self._last_used.items()
            if now - last > self._idle_timeout
        ]
        for cid in to_evict:
            await self.evict_pool(cid)
        if to_evict:
            logger.info("Evicted %d idle pools: %s", len(to_evict), to_evict)
        return len(to_evict)

    async def evict_all(self) -> None:
        """Close every pool.  Called on application shutdown."""
        conn_ids = list(self._registry.keys())
        for cid in conn_ids:
            await self.evict_pool(cid)
        logger.info("All %d org DB pools closed", len(conn_ids))

    # ── Per-org pool limit ────────────────────────────────────────────────────

    async def _ensure_org_pool_limit(self, org_id: str, new_conn_id: str) -> None:
        """
        If adding new_conn_id would exceed max_pools_per_org for this org,
        evict the oldest-idle existing pool belonging to this org.
        Must be called inside self._lock.
        """
        org_ids = self._org_conn_ids.get(org_id, [])
        while len(org_ids) >= self._max_pools_per_org:
            # Find oldest-idle pool for this org
            oldest = min(
                (cid for cid in org_ids if cid in self._last_used),
                key=lambda c: self._last_used.get(c, 0),
                default=None,
            )
            if oldest:
                logger.warning(
                    "Org %s hit pool limit (%d); evicting idle pool %s",
                    org_id, self._max_pools_per_org, oldest,
                )
                # Release lock temporarily to evict (evict_pool acquires it)
                # We remove manually here since we hold the lock
                entry = self._registry.pop(oldest, None)
                self._last_used.pop(oldest, None)
                org_ids.remove(oldest)
                if entry:
                    pool, db_type = entry
                    try:
                        if db_type == "mysql":
                            pool.close()
                        else:
                            await pool.close()
                    except Exception:
                        pass
            else:
                break

    # ── Vector DB stubs ───────────────────────────────────────────────────────

    @staticmethod
    def is_vector_db(conn_row: Dict[str, Any]) -> bool:
        """
        Return True if *conn_row* represents a vector database (Qdrant or pgvector).

        Vector connections use extra_options for collection_name / api_key and
        cannot use get_connection() — call get_vector_client() instead.
        """
        return conn_row.get("db_type") in ("qdrant", "pgvector")

    async def get_vector_client(
        self,
        conn_id: str,
        conn_row: Dict[str, Any],
        org_id: str,
    ):
        """
        Return an appropriate vector-DB client for *conn_row*.

        Currently a scaffold.  Full implementation routes to:
          • Qdrant  → providers_rag QdrantClient (REST / gRPC)
          • pgvector → asyncpg pool with pgvector extension

        The existing providers_rag pipeline (app/providers_rag/) handles actual
        RAG retrieval once a client is obtained.

        Raises NotImplementedError until full RAG routing is wired in.
        """
        db_type = conn_row.get("db_type")
        if db_type == "qdrant":
            # Future: decrypt host/api_key from extra_options, create QdrantClient
            raise NotImplementedError(
                "Qdrant vector client is scaffolded but not yet fully implemented. "
                "Use the existing providers_rag pipeline for Qdrant access."
            )
        elif db_type == "pgvector":
            # Future: create asyncpg pool with pgvector extension loaded
            raise NotImplementedError(
                "pgvector client is scaffolded but not yet fully implemented."
            )
        else:
            raise ValueError(
                f"get_vector_client() called for non-vector db_type={db_type!r}"
            )

    # ── Diagnostics ──────────────────────────────────────────────────────────

    @property
    def pool_count(self) -> int:
        return len(self._registry)

    def pool_ids(self) -> list:
        return list(self._registry.keys())


# ── Module-level singleton ────────────────────────────────────────────────────

_manager: Optional[DynamicConnectionManager] = None


def init_connection_manager(
    crypto: CredentialCrypto,
    max_pools_per_org: int = 3,
    idle_timeout: int = _DEFAULT_IDLE_TIMEOUT,
) -> DynamicConnectionManager:
    """Initialise the global DynamicConnectionManager.  Call once in lifespan."""
    global _manager
    _manager = DynamicConnectionManager(
        crypto=crypto,
        max_pools_per_org=max_pools_per_org,
        idle_timeout=idle_timeout,
    )
    return _manager


def get_connection_manager() -> DynamicConnectionManager:
    """Return the singleton.  Raises RuntimeError if not yet initialised."""
    if _manager is None:
        raise RuntimeError(
            "DynamicConnectionManager not initialised.  "
            "Call init_connection_manager() during app startup."
        )
    return _manager


# ── Module-level exports for convenience ─────────────────────────────────────

def is_vector_db(conn_row: Dict[str, Any]) -> bool:
    """
    Return True if *conn_row* represents a vector database (Qdrant or pgvector).
    
    This is a convenience wrapper around DynamicConnectionManager.is_vector_db().
    """
    return DynamicConnectionManager.is_vector_db(conn_row)
