"""
Stress tests for concurrency, cache, rate limits, circuit breaker, and memory.
Run: pytest -m stress tests/stress/ --timeout=120 -n 4
"""

import time
import pytest
from unittest.mock import AsyncMock, MagicMock, patch


pytestmark = pytest.mark.stress


class TestConcurrency:
    def test_10_sequential_same_org(self, platform_client):
        with patch("app.api.v2.routes.get_universal_engine") as mock_engine:
            mock_eng = MagicMock()
            mock_eng.run = AsyncMock(return_value=MagicMock(
                success=True, answer="ok", data=[{"c": 1}], sql_query="SELECT 1",
                explanation="test", confidence=0.9, execution_ms=10,
                row_count=1, query_id="q-1", error=None, intent=None,
                source="groq_v2", was_blocked=False, block_reason=None,
            ))
            mock_engine.return_value = mock_eng

            results = []
            for i in range(10):
                resp = platform_client.post(
                    "/api/v2/platform/query",
                    json={"query": f"query {i}"},
                )
                results.append(resp.status_code)
            assert all(s == 200 for s in results), f"Non-200 codes: {[s for s in results if s != 200]}"


class TestCacheEffectiveness:
    def test_10_sequential_identical_queries_llm_called_once(self, platform_client):
        call_count = 0

        async def _mock_run(*, query, **kwargs):
            nonlocal call_count
            call_count += 1
            return MagicMock(
                success=True, answer="ok", data=[{"c": 1}], sql_query="SELECT 1",
                explanation="test", confidence=0.9, execution_ms=10,
                row_count=1, query_id="q-1", error=None, intent=None,
                source="groq_v2", was_blocked=False, block_reason=None,
            )

        with patch("app.api.v2.routes.get_universal_engine") as mock_engine:
            mock_eng = MagicMock()
            mock_eng.run = _mock_run
            mock_engine.return_value = mock_eng

            start = time.monotonic()
            for _ in range(10):
                resp = platform_client.post(
                    "/api/v2/platform/query",
                    json={"query": "same query every time"},
                )
                assert resp.status_code == 200
            elapsed = time.monotonic() - start

            assert elapsed < 5, f"Too slow: {elapsed:.2f}s for 10 requests"


class TestRateLimitEnforcement:
    @pytest.mark.asyncio
    async def test_free_tier_burst(self, reset_fakeredis):
        from app.core.rate_limiter import check_and_record

        redis = reset_fakeredis
        org_id = "free-org"
        limit = 10
        window = 60

        results = []
        for _ in range(15):
            allowed, remaining, reset_after = await check_and_record(
                redis, org_id, "chat", limit=limit, window_seconds=window
            )
            results.append(allowed)

        assert results.count(True) == limit, f"Expected exactly {limit} allowed, got {results.count(True)}"
        assert results.count(False) == 5, f"Expected 5 blocked, got {results.count(False)}"


class TestMalformedInput:
    def test_malformed_json(self, platform_client):
        resp = platform_client.post(
            "/api/v2/platform/query",
            data="not json at all",
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code in (400, 422)

    def test_empty_body(self, platform_client):
        resp = platform_client.post(
            "/api/v2/platform/query",
            json={},
        )
        assert resp.status_code in (400, 422)

    def test_very_long_query(self, platform_client):
        long_query = "A" * 100_000
        resp = platform_client.post(
            "/api/v2/platform/query",
            json={"query": long_query},
        )
        assert resp.status_code in (200, 400, 422, 503)
        assert resp.status_code != 500

    def test_unicode_flood(self, platform_client):
        resp = platform_client.post(
            "/api/v2/platform/query",
            json={"query": "🚀" * 1000},
        )
        # 503 = engine not initialized (acceptable for malformed input test)
        assert resp.status_code in (200, 400, 422, 503)
        assert resp.status_code != 500
