"""
Unit tests for CircuitBreaker.
"""

import asyncio
import pytest

from app.core.circuit_breaker import CircuitBreaker, CircuitBreakerOpen, CircuitState


class TestCircuitBreakerStates:
    @pytest.mark.asyncio
    async def test_closed_allows_calls(self):
        cb = CircuitBreaker("test", failure_threshold=3, recovery_timeout=1.0)
        async def good():
            return "ok"
        result = await cb.call(good)
        assert result == "ok"
        assert cb.state == CircuitState.CLOSED

    @pytest.mark.asyncio
    async def test_closed_to_open_after_failures(self):
        cb = CircuitBreaker("test", failure_threshold=3, recovery_timeout=60.0)
        async def bad():
            raise RuntimeError("boom")

        # 3 consecutive failures should OPEN
        for _ in range(3):
            with pytest.raises(RuntimeError):
                await cb.call(bad)

        assert cb.state == CircuitState.OPEN

    @pytest.mark.asyncio
    async def test_open_rejects_immediately(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60.0)
        async def bad():
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError):
            await cb.call(bad)

        with pytest.raises(CircuitBreakerOpen):
            await cb.call(bad)

    @pytest.mark.asyncio
    async def test_open_to_half_open_after_timeout(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=0.1)
        async def bad():
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError):
            await cb.call(bad)

        assert cb.state == CircuitState.OPEN
        await asyncio.sleep(0.15)

        # First call in HALF_OPEN should be allowed
        async def good():
            return "recovered"
        result = await cb.call(good)
        assert result == "recovered"
        assert cb.state == CircuitState.CLOSED

    @pytest.mark.asyncio
    async def test_half_open_to_open_on_failure(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=0.1)
        async def bad():
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError):
            await cb.call(bad)

        await asyncio.sleep(0.15)

        with pytest.raises(RuntimeError):
            await cb.call(bad)

        assert cb.state == CircuitState.OPEN

    @pytest.mark.asyncio
    async def test_success_resets_failure_count(self):
        cb = CircuitBreaker("test", failure_threshold=5, recovery_timeout=60.0)
        async def bad():
            raise RuntimeError("boom")
        async def good():
            return "ok"

        # 4 failures
        for _ in range(4):
            with pytest.raises(RuntimeError):
                await cb.call(bad)

        # 1 success should decay failure count by 1 (now 3)
        await cb.call(good)

        # 1 more failure should NOT open (failure count was at 4, then 3 after success, now 4)
        with pytest.raises(RuntimeError):
            await cb.call(bad)

        assert cb.state == CircuitState.CLOSED

    @pytest.mark.asyncio
    async def test_concurrent_open_rejection(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60.0)
        async def bad():
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError):
            await cb.call(bad)

        # Both should be rejected, no race condition
        results = await asyncio.gather(
            cb.call(bad),
            cb.call(bad),
            return_exceptions=True,
        )
        assert all(isinstance(r, CircuitBreakerOpen) for r in results)

    def test_reset_manual(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60.0)
        cb._state = CircuitState.OPEN
        cb.reset()
        assert cb.state == CircuitState.CLOSED

    def test_stats(self):
        cb = CircuitBreaker("test", failure_threshold=3, recovery_timeout=30.0)
        stats = cb.get_stats()
        assert stats["name"] == "test"
        assert stats["state"] == "closed"
        assert stats["failure_count"] == 0
