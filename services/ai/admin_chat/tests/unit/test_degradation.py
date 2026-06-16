"""
Unit tests for degradation strategy.
"""

import pytest

from app.core.degradation import DegradationStrategy, CACHED_PATTERNS
from app.models.state_models import StateConfig


@pytest.fixture
def strategy():
    return DegradationStrategy()


@pytest.fixture
def mock_state():
    return StateConfig(
        code="bauchi",
        name="Bauchi State",
        region="North-East",
        capital="Bauchi",
        db_filter="Bauchi",
        hospitals=[],
        health_context="",
    )


class TestCachedPatterns:
    def test_total_claims_match(self, strategy, mock_state):
        pattern = strategy.find_cached_pattern("What are the total claims?", mock_state)
        assert pattern is not None
        assert "total_claims" in pattern["pattern_name"]
        assert "Bauchi" in pattern["sql"]

    def test_claims_by_status_match(self, strategy, mock_state):
        pattern = strategy.find_cached_pattern("Show claims by status", mock_state)
        assert pattern is not None
        assert "claims_by_status" in pattern["pattern_name"]

    def test_provider_count_match(self, strategy, mock_state):
        pattern = strategy.find_cached_pattern("How many providers are there?", mock_state)
        assert pattern is not None
        assert "provider_count" in pattern["pattern_name"]

    def test_enrollee_count_match(self, strategy, mock_state):
        pattern = strategy.find_cached_pattern("How many enrollees?", mock_state)
        assert pattern is not None
        assert "enrollee_count" in pattern["pattern_name"]

    def test_no_match_returns_none(self, strategy, mock_state):
        pattern = strategy.find_cached_pattern("What is the GDP of Mars?", mock_state)
        assert pattern is None

    def test_case_insensitive_match(self, strategy, mock_state):
        pattern = strategy.find_cached_pattern("TOTAL CLAIMS", mock_state)
        assert pattern is not None


class TestFormatCachedNarrative:
    def test_formats_state_name(self, strategy, mock_state):
        template = "{state_name} has {total_claims} claims."
        result = strategy.format_cached_narrative(
            template, mock_state, [{"total_claims": 42}]
        )
        assert "Bauchi State" in result
        assert "42" in result

    def test_no_results_fallback(self, strategy, mock_state):
        template = "{state_name} has {total_claims} claims."
        result = strategy.format_cached_narrative(template, mock_state, [])
        assert "Bauchi State" in result

    def test_key_error_fallback(self, strategy, mock_state):
        template = "{state_name} has {missing_key} claims."
        result = strategy.format_cached_narrative(
            template, mock_state, [{"total_claims": 42}]
        )
        assert "Query returned" in result


class TestBuildApologyResponse:
    def test_has_degraded_flag(self, strategy, mock_state):
        resp = strategy.build_apology_response("random query", mock_state)
        assert "degraded" in resp["error"].lower() or "temporarily" in resp["error"].lower()
        assert resp["degradation_level"] == 3

    def test_has_suggested_queries(self, strategy, mock_state):
        resp = strategy.build_apology_response("random query", mock_state)
        assert "suggested_queries" in resp
        assert len(resp["suggested_queries"]) > 0

    def test_includes_state_name(self, strategy, mock_state):
        resp = strategy.build_apology_response("random query", mock_state)
        assert "Bauchi State" in resp["error"] or "Bauchi" in resp["error"]

    def test_status_not_error(self, strategy, mock_state):
        resp = strategy.build_apology_response("random query", mock_state)
        # The response should indicate degraded service, not a hard error
        assert "success" in resp
        assert resp["success"] is False
