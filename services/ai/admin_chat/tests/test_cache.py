"""
Tests for QueryCache - Redis caching with state isolation.
Uses fakeredis for in-process testing without a Redis server.
"""
import pytest
import json
from unittest.mock import AsyncMock, patch, MagicMock

from app.core.redis_cache import QueryCache


class FakeRedis:
    """In-memory Redis mock for testing without a real server."""

    def __init__(self):
        self._store = {}

    async def ping(self):
        return True

    async def get(self, key):
        entry = self._store.get(key)
        if entry is None:
            return None
        return entry["value"]

    async def setex(self, key, ttl, value):
        self._store[key] = {"value": value, "ttl": ttl}

    async def delete(self, *keys):
        for key in keys:
            self._store.pop(key, None)

    async def scan(self, cursor=0, match=None, count=100):
        import fnmatch
        matched = []
        if match:
            for key in self._store:
                if fnmatch.fnmatch(key, match):
                    matched.append(key)
        return 0, matched

    async def info(self, section=None):
        if section == "stats":
            return {"keyspace_hits": 10, "keyspace_misses": 2}
        if section == "keyspace":
            return {"db0": f"keys={len(self._store)}"}
        return {}

    async def aclose(self):
        pass


@pytest.fixture
def cache():
    """Create a QueryCache with injected FakeRedis."""
    qc = QueryCache("redis://localhost:6379/0")
    qc._client = FakeRedis()
    return qc


class TestKeyGeneration:
    def test_key_includes_state(self, cache):
        key = cache._generate_key("total claims", "zamfara")
        assert key.startswith("hiva:zamfara:")

    def test_different_states_different_keys(self, cache):
        key_z = cache._generate_key("total claims", "zamfara")
        key_k = cache._generate_key("total claims", "kano")
        assert key_z != key_k
        assert "zamfara" in key_z
        assert "kano" in key_k

    def test_same_query_same_key(self, cache):
        key1 = cache._generate_key("total claims", "zamfara")
        key2 = cache._generate_key("total claims", "zamfara")
        assert key1 == key2

    def test_case_insensitive(self, cache):
        key1 = cache._generate_key("Total Claims", "zamfara")
        key2 = cache._generate_key("total claims", "zamfara")
        assert key1 == key2


class TestCacheOperations:
    @pytest.mark.asyncio
    async def test_set_and_get(self, cache):
        await cache.set("test query", "zamfara", {"data": [1, 2, 3]})
        result = await cache.get("test query", "zamfara")
        assert result is not None
        assert result["data"] == [1, 2, 3]

    @pytest.mark.asyncio
    async def test_cache_miss(self, cache):
        result = await cache.get("nonexistent", "zamfara")
        assert result is None

    @pytest.mark.asyncio
    async def test_state_isolation(self, cache):
        """Zamfara cache must not leak to Kano."""
        await cache.set("total claims", "zamfara", {"total": 100})
        await cache.set("total claims", "kano", {"total": 500})

        zam = await cache.get("total claims", "zamfara")
        kan = await cache.get("total claims", "kano")
        assert zam["total"] == 100
        assert kan["total"] == 500

    @pytest.mark.asyncio
    async def test_invalidate_specific(self, cache):
        await cache.set("test", "zamfara", {"data": 1})
        await cache.invalidate("test", "zamfara")
        result = await cache.get("test", "zamfara")
        assert result is None

    @pytest.mark.asyncio
    async def test_invalidate_state(self, cache):
        await cache.set("q1", "zamfara", {"d": 1})
        await cache.set("q2", "zamfara", {"d": 2})
        await cache.invalidate_state("zamfara")
        assert await cache.get("q1", "zamfara") is None
        assert await cache.get("q2", "zamfara") is None


class TestCacheResilience:
    @pytest.mark.asyncio
    async def test_get_returns_none_when_no_client(self):
        cache = QueryCache("redis://localhost:6379/0")
        cache._client = None
        result = await cache.get("test", "zamfara")
        assert result is None

    @pytest.mark.asyncio
    async def test_set_no_crash_when_no_client(self):
        cache = QueryCache("redis://localhost:6379/0")
        cache._client = None
        await cache.set("test", "zamfara", {"data": 1})  # Should not raise

    @pytest.mark.asyncio
    async def test_get_returns_none_on_error(self, cache):
        async def fail_get(key):
            raise ConnectionError("Redis down")
        cache._client.get = fail_get
        result = await cache.get("test", "zamfara")
        assert result is None


class TestCacheStats:
    @pytest.mark.asyncio
    async def test_stats_when_available(self, cache):
        stats = await cache.get_stats()
        assert stats["connected"] is True
        assert "hits" in stats

    @pytest.mark.asyncio
    async def test_stats_when_unavailable(self):
        cache = QueryCache("redis://localhost:6379/0")
        cache._client = None
        stats = await cache.get_stats()
        assert stats["connected"] is False


class TestTTL:
    def test_aggregate_ttl(self, cache):
        assert cache._get_ttl("aggregate") == 1800

    def test_trend_ttl(self, cache):
        assert cache._get_ttl("trend") == 3600

    def test_detail_ttl(self, cache):
        assert cache._get_ttl("detail") == 900

    def test_default_ttl(self, cache):
        assert cache._get_ttl("unknown") == 3600
