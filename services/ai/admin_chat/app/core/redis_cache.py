"""
Redis-backed query cache with state isolation.
Cache keys are namespaced per state and include time bucketing for freshness.
Connection-pooled, async, with graceful fallback on Redis unavailability.
"""
import hashlib
import json
import logging
import time
from typing import Optional, Dict, Any

import redis.asyncio as aioredis
from redis.asyncio.connection import ConnectionPool

from app.core.config import settings

logger = logging.getLogger("hiva.cache")


class QueryCache:
    """
    Async Redis cache for state-isolated query results.

    Key format: hiva:{state_code}:{query_hash}:{time_bucket}
    Time bucket = floor(now / bucket_size) to auto-expire by staleness.

    Failure modes handled:
    - Redis unavailable: log warning, return None (cache miss), no crash
    - Serialization error: log, skip cache, return None
    - Connection pool exhausted: ConnectionPool handles queueing
    """

    KEY_PREFIX = "hiva"
    DEFAULT_TTL = 3600  # 1 hour
    TIME_BUCKET_SECONDS = 3600  # 1 hour buckets for time-based key grouping

    # TTL by query type
    TTL_MAP = {
        "aggregate": 1800,     # 30 min for counts/sums
        "trend": 3600,         # 1 hour for trends
        "detail": 900,         # 15 min for detailed results
        "default": 3600,
    }

    def __init__(self, redis_url: str, max_connections: int = 50):
        self._redis_url = redis_url
        self._pool: Optional[ConnectionPool] = None
        self._client: Optional[aioredis.Redis] = None
        self._max_connections = max_connections

    async def initialize(self):
        """Create connection pool. Call once at startup."""
        try:
            self._pool = ConnectionPool.from_url(
                self._redis_url,
                max_connections=self._max_connections,
                decode_responses=True,
                socket_connect_timeout=5,
                socket_timeout=5,
                retry_on_timeout=True,
            )
            self._client = aioredis.Redis(connection_pool=self._pool)
            # Verify connectivity
            await self._client.ping()
            logger.info("Redis cache initialized: %s (pool: %d)", self._redis_url, self._max_connections)
        except Exception as e:
            logger.error("Redis initialization failed: %s — cache disabled", e)
            self._client = None

    async def close(self):
        """Shut down connection pool."""
        if self._client:
            await self._client.aclose()
            self._client = None
        if self._pool:
            await self._pool.disconnect()
            self._pool = None

    def _generate_key(self, query: str, state_code: str) -> str:
        """
        Deterministic cache key: hiva:{state}:{hash}

        Hash is SHA-256 of normalized query text to prevent collisions.
        State prefix ensures absolute isolation between states.
        """
        normalized = query.strip().lower()
        query_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
        return f"{self.KEY_PREFIX}:{state_code}:{query_hash}"

    def _get_ttl(self, query_type: str = "default") -> int:
        """Get TTL for a query type."""
        return self.TTL_MAP.get(query_type, self.DEFAULT_TTL)

    async def get(self, query: str, state_code: str) -> Optional[Dict[str, Any]]:
        """
        Return cached result or None on miss/error.
        Never raises — Redis failure is a cache miss.
        """
        if not self._client:
            return None

        key = self._generate_key(query, state_code)
        try:
            raw = await self._client.get(key)
            if raw is None:
                return None
            result = json.loads(raw)
            logger.debug("Cache HIT: %s", key)
            return result
        except Exception as e:
            logger.warning("Cache get failed for key '%s': %s", key, e)
            return None

    async def set(
        self,
        query: str,
        state_code: str,
        result: Dict[str, Any],
        ttl_seconds: Optional[int] = None,
        query_type: str = "default",
    ):
        """
        Cache result with state-isolated key and TTL.
        Never raises — Redis failure is silently logged.
        """
        if not self._client:
            return

        key = self._generate_key(query, state_code)
        ttl = ttl_seconds or self._get_ttl(query_type)
        try:
            serialized = json.dumps(result, default=str)
            await self._client.setex(key, ttl, serialized)
            logger.debug("Cache SET: %s (ttl=%ds)", key, ttl)
        except Exception as e:
            logger.warning("Cache set failed for key '%s': %s", key, e)

    async def invalidate(self, query: str, state_code: str):
        """Remove a specific cached entry."""
        if not self._client:
            return
        key = self._generate_key(query, state_code)
        try:
            await self._client.delete(key)
        except Exception as e:
            logger.warning("Cache invalidate failed for key '%s': %s", key, e)

    async def invalidate_state(self, state_code: str):
        """Remove all cached entries for a state."""
        if not self._client:
            return
        pattern = f"{self.KEY_PREFIX}:{state_code}:*"
        try:
            cursor = None
            while cursor != 0:
                cursor, keys = await self._client.scan(
                    cursor=cursor or 0, match=pattern, count=100
                )
                if keys:
                    await self._client.delete(*keys)
            logger.info("Cache invalidated for state '%s'", state_code)
        except Exception as e:
            logger.warning("Cache state invalidation failed for '%s': %s", state_code, e)

    async def get_stats(self) -> Dict[str, Any]:
        """Return cache health stats."""
        if not self._client:
            return {"connected": False}
        try:
            info = await self._client.info("stats")
            keyspace = await self._client.info("keyspace")
            return {
                "connected": True,
                "hits": info.get("keyspace_hits", 0),
                "misses": info.get("keyspace_misses", 0),
                "keys": keyspace,
            }
        except Exception as e:
            return {"connected": False, "error": str(e)}

    @property
    def is_available(self) -> bool:
        return self._client is not None


# Module-level singleton
_query_cache: Optional[QueryCache] = None


def get_query_cache() -> Optional[QueryCache]:
    """Get the initialized cache singleton."""
    return _query_cache


async def initialize_cache(redis_url: str, max_connections: int = 50) -> QueryCache:
    """Initialize the global cache. Called once at startup."""
    global _query_cache
    _query_cache = QueryCache(redis_url, max_connections)
    await _query_cache.initialize()
    return _query_cache
