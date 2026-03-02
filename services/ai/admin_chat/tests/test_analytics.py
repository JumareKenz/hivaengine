"""
Tests for AnalyticsEngine - anomaly detection and trend analysis.
"""
import pytest
from app.core.analytics_engine import AnalyticsEngine


@pytest.fixture
def engine():
    return AnalyticsEngine()


class TestComputeStats:
    def test_basic_stats(self, engine):
        values = [1.0, 2.0, 3.0, 4.0, 5.0]
        stats = engine._compute_stats(values)
        assert stats["count"] == 5
        assert stats["mean"] == 3.0
        assert stats["median"] == 3.0
        assert stats["min"] == 1.0
        assert stats["max"] == 5.0

    def test_single_value(self, engine):
        stats = engine._compute_stats([42.0])
        assert stats["count"] == 1
        assert stats["mean"] == 42.0
        assert stats["std"] == 0.0

    def test_empty(self, engine):
        assert engine._compute_stats([]) == {}


class TestAnomalyDetection:
    def test_detects_outlier(self, engine):
        data = [
            {"value": 10},
            {"value": 12},
            {"value": 11},
            {"value": 13},
            {"value": 10},
            {"value": 100},  # outlier
        ]
        result = engine.analyze(data)
        assert len(result.anomalies) > 0
        outlier_values = [a.value for a in result.anomalies]
        assert 100.0 in outlier_values

    def test_no_anomalies_in_uniform_data(self, engine):
        data = [{"value": i} for i in range(10, 20)]
        result = engine.analyze(data)
        assert len(result.anomalies) == 0

    def test_handles_non_numeric(self, engine):
        data = [
            {"name": "alice", "count": 10},
            {"name": "bob", "count": 12},
            {"name": "carol", "count": 11},
        ]
        result = engine.analyze(data)
        # Should only analyze 'count', not 'name'
        for a in result.anomalies:
            assert a.column == "count"


class TestTrendDetection:
    def test_increasing_trend(self, engine):
        data = [{"month": i, "claims": i * 10} for i in range(1, 11)]
        result = engine.analyze(data)
        claim_trends = [t for t in result.trends if t.column == "claims"]
        assert len(claim_trends) > 0
        assert claim_trends[0].direction == "increasing"
        assert claim_trends[0].r_squared > 0.9

    def test_decreasing_trend(self, engine):
        data = [{"month": i, "claims": 100 - i * 10} for i in range(1, 11)]
        result = engine.analyze(data)
        claim_trends = [t for t in result.trends if t.column == "claims"]
        assert len(claim_trends) > 0
        assert claim_trends[0].direction == "decreasing"

    def test_no_trend_in_random(self, engine):
        # Alternating high-low should have poor R²
        data = [{"value": 100 if i % 2 == 0 else 0} for i in range(10)]
        result = engine.analyze(data)
        # Trends with low R² are filtered out
        for t in result.trends:
            if t.column == "value":
                assert t.r_squared >= 0.3

    def test_insufficient_data(self, engine):
        data = [{"value": 10}]
        result = engine.analyze(data)
        assert len(result.trends) == 0
        assert len(result.anomalies) == 0


class TestSummaryStats:
    def test_summary_for_numeric_columns(self, engine):
        data = [
            {"state": "Zamfara", "claims": 100, "cost": 5000},
            {"state": "Zamfara", "claims": 150, "cost": 7500},
            {"state": "Zamfara", "claims": 120, "cost": 6000},
        ]
        result = engine.analyze(data)
        assert "claims" in result.summary_stats
        assert "cost" in result.summary_stats
        assert "state" not in result.summary_stats  # non-numeric excluded
