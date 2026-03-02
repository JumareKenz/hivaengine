"""
Chaos Engineering Test Suite - Verify resilience under failure conditions.
Tests circuit breaker, degradation, and recovery.
"""
import pytest
import asyncio
import time
from unittest.mock import AsyncMock, patch, MagicMock

from app.core.circuit_breaker import CircuitBreaker, CircuitState, CircuitBreakerOpen
from app.core.degradation import DegradationStrategy
from app.models.state_models import StateConfig


@pytest.fixture
def zamfara():
    return StateConfig(
        name="Zamfara State", code="zamfara", region="North-West",
        capital="Gusau", db_filter="Zamfara", hospitals=[], health_context="",
    )


class TestCircuitBreaker:
    """Verify circuit breaker behavior under failure"""

    @pytest.mark.asyncio
    async def test_circuit_opens_after_threshold(self):
        """Circuit should open after failure_threshold failures"""
        cb = CircuitBreaker(name="test", failure_threshold=3, recovery_timeout=1.0)

        async def failing_func():
            raise RuntimeError("Service down")

        for _ in range(3):
            with pytest.raises(RuntimeError):
                await cb.call(failing_func)

        assert cb.state == CircuitState.OPEN

    @pytest.mark.asyncio
    async def test_open_circuit_rejects_immediately(self):
        """Open circuit should reject calls without executing function"""
        cb = CircuitBreaker(name="test", failure_threshold=1, recovery_timeout=60.0)

        async def failing_func():
            raise RuntimeError("fail")

        with pytest.raises(RuntimeError):
            await cb.call(failing_func)

        assert cb.state == CircuitState.OPEN

        call_count = 0
        async def tracked_func():
            nonlocal call_count
            call_count += 1
            return "ok"

        with pytest.raises(CircuitBreakerOpen):
            await cb.call(tracked_func)

        assert call_count == 0  # Function never called

    @pytest.mark.asyncio
    async def test_circuit_recovers_after_timeout(self):
        """Circuit should transition to HALF_OPEN after recovery timeout"""
        cb = CircuitBreaker(
            name="test", failure_threshold=1, recovery_timeout=0.1
        )

        async def failing_func():
            raise RuntimeError("fail")

        with pytest.raises(RuntimeError):
            await cb.call(failing_func)

        assert cb.state == CircuitState.OPEN

        # Wait for recovery timeout
        await asyncio.sleep(0.15)

        async def success_func():
            return "recovered"

        result = await cb.call(success_func)
        assert result == "recovered"
        assert cb.state == CircuitState.CLOSED

    @pytest.mark.asyncio
    async def test_half_open_failure_reopens(self):
        """Failure during HALF_OPEN should reopen the circuit"""
        cb = CircuitBreaker(
            name="test", failure_threshold=1, recovery_timeout=0.1,
            half_open_max_calls=1,
        )

        async def failing_func():
            raise RuntimeError("fail")

        # Open the circuit
        with pytest.raises(RuntimeError):
            await cb.call(failing_func)
        assert cb.state == CircuitState.OPEN

        # Wait for recovery
        await asyncio.sleep(0.15)

        # Fail again during half-open
        with pytest.raises(RuntimeError):
            await cb.call(failing_func)

        assert cb.state == CircuitState.OPEN

    @pytest.mark.asyncio
    async def test_success_decays_failure_count(self):
        """Successful calls should decay the failure count"""
        cb = CircuitBreaker(name="test", failure_threshold=5, recovery_timeout=1.0)

        async def failing_func():
            raise RuntimeError("fail")

        async def success_func():
            return "ok"

        # 3 failures
        for _ in range(3):
            with pytest.raises(RuntimeError):
                await cb.call(failing_func)

        assert cb._failure_count == 3

        # 2 successes should decay
        await cb.call(success_func)
        await cb.call(success_func)

        assert cb._failure_count == 1

    @pytest.mark.asyncio
    async def test_circuit_stats(self):
        """Circuit should track statistics"""
        cb = CircuitBreaker(name="test", failure_threshold=3, recovery_timeout=1.0)

        async def success_func():
            return "ok"

        async def failing_func():
            raise RuntimeError("fail")

        await cb.call(success_func)
        await cb.call(success_func)
        with pytest.raises(RuntimeError):
            await cb.call(failing_func)

        stats = cb.get_stats()
        assert stats["name"] == "test"
        assert stats["total_calls"] == 3
        assert stats["total_failures"] == 1

    def test_manual_reset(self):
        """Manual reset should close the circuit"""
        cb = CircuitBreaker(name="test", failure_threshold=1)
        cb._state = CircuitState.OPEN
        cb._failure_count = 10

        cb.reset()

        assert cb.state == CircuitState.CLOSED
        assert cb._failure_count == 0


class TestDegradation:
    """Verify graceful degradation chain"""

    def test_cached_pattern_match(self, zamfara):
        """Known query patterns should match cached SQL"""
        strategy = DegradationStrategy()

        result = strategy.find_cached_pattern("total claims", zamfara)
        assert result is not None
        assert "Zamfara" in result["sql"]
        assert result["pattern_name"] == "total_claims"

    def test_cached_pattern_with_variations(self, zamfara):
        """Pattern matching should handle query variations"""
        strategy = DegradationStrategy()

        variants = [
            "how many claims are there",
            "count of claims",
            "number of claims",
            "total claims in the state",
        ]
        for query in variants:
            result = strategy.find_cached_pattern(query, zamfara)
            assert result is not None, f"No match for '{query}'"
            assert "Zamfara" in result["sql"]

    def test_no_match_for_unknown_query(self, zamfara):
        """Unknown queries should not match any cached pattern"""
        strategy = DegradationStrategy()
        result = strategy.find_cached_pattern(
            "what is the weather today", zamfara
        )
        assert result is None

    def test_cached_narrative_formatting(self, zamfara):
        """Cached narrative templates should format with results"""
        strategy = DegradationStrategy()
        template = "{state_name} has {total_claims} total claims in the system."
        results = [{"total_claims": 1500}]

        narrative = strategy.format_cached_narrative(template, zamfara, results)
        assert "Zamfara State" in narrative
        assert "1500" in narrative

    def test_apology_response(self, zamfara):
        """Level 3 degradation should provide helpful error"""
        strategy = DegradationStrategy()
        response = strategy.build_apology_response("complex query", zamfara)

        assert response["success"] is False
        assert response["degradation_level"] == 3
        assert "Zamfara State" in response["error"]
        assert "suggested_queries" in response
        assert len(response["suggested_queries"]) > 0

    def test_claims_by_status_pattern(self, zamfara):
        """Claims by status should match"""
        strategy = DegradationStrategy()
        result = strategy.find_cached_pattern("claims by status", zamfara)
        assert result is not None
        assert "GROUP BY" in result["sql"]
        assert "Zamfara" in result["sql"]

    def test_provider_count_pattern(self, zamfara):
        """Provider count queries should match"""
        strategy = DegradationStrategy()
        result = strategy.find_cached_pattern("how many providers", zamfara)
        assert result is not None
        assert "providers" in result["sql"].lower()

    def test_enrollee_count_pattern(self, zamfara):
        """Enrollee count queries should match"""
        strategy = DegradationStrategy()
        result = strategy.find_cached_pattern("total enrollees", zamfara)
        assert result is not None
        assert "users" in result["sql"].lower()


class TestGroqFailureMidQuery:
    """Simulate Groq connection failure during query processing"""

    @pytest.mark.asyncio
    async def test_groq_timeout_handled(self):
        """Groq timeout should not hang the service"""
        from app.core.nl_to_sql import StateAwareSQLEngine

        engine = StateAwareSQLEngine()
        zamfara = StateConfig(
            name="Zamfara State", code="zamfara", region="North-West",
            capital="Gusau", db_filter="Zamfara", hospitals=[], health_context="",
        )

        with patch("app.core.nl_to_sql.groq_client") as mock_groq, \
             patch("app.core.nl_to_sql.sql_generator") as mock_gen:

            mock_groq.generate = AsyncMock(
                side_effect=asyncio.TimeoutError("Groq timeout")
            )
            mock_gen._get_schema_info = AsyncMock(return_value={})
            mock_gen._format_schema_for_prompt.return_value = ""

            result = await asyncio.wait_for(
                engine.generate("total claims", zamfara),
                timeout=5.0,
            )

            assert result["error"] is not None
            assert result["sql"] is None

    @pytest.mark.asyncio
    async def test_groq_partial_response_handled(self):
        """Partial/invalid Groq response should not crash"""
        from app.core.nl_to_sql import StateAwareSQLEngine

        engine = StateAwareSQLEngine()
        zamfara = StateConfig(
            name="Zamfara State", code="zamfara", region="North-West",
            capital="Gusau", db_filter="Zamfara", hospitals=[], health_context="",
        )

        with patch("app.core.nl_to_sql.groq_client") as mock_groq, \
             patch("app.core.nl_to_sql.sql_generator") as mock_gen:

            # Return garbage
            mock_groq.generate = AsyncMock(return_value="I cannot help with that.")
            mock_gen._get_schema_info = AsyncMock(return_value={})
            mock_gen._format_schema_for_prompt.return_value = ""

            result = await engine.generate("total claims", zamfara)
            assert result["error"] is not None


class TestConfigCorruption:
    """Verify behavior when state config is invalid"""

    def test_missing_yaml_fails_fast(self):
        """Missing YAML file should fail immediately"""
        from app.core.state_config import StateConfigManager

        mgr = StateConfigManager()
        with pytest.raises(FileNotFoundError):
            mgr.initialize("/nonexistent/path/states.yaml")

    def test_invalid_yaml_fails_fast(self, tmp_path):
        """Invalid YAML content should fail fast"""
        from app.core.state_config import StateConfigManager

        bad_yaml = tmp_path / "bad.yaml"
        bad_yaml.write_text("states:\n  zamfara:\n    - invalid list")

        mgr = StateConfigManager()
        with pytest.raises(Exception):
            mgr.initialize(str(bad_yaml))
