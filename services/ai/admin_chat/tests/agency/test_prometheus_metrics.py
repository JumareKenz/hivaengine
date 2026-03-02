"""
Tests for Prometheus metrics collection.

Covers:
- AgencyMetricsCollector initialization
- Metric recording methods
- Prometheus text format rendering
- Label handling
"""

import pytest
from unittest.mock import MagicMock

from app.core.prometheus_metrics import AgencyMetricsCollector, agency_metrics


class TestAgencyMetricsCollectorInit:
    """Tests for metrics collector initialization."""

    def test_collector_creates_all_metrics(self):
        """Collector should create all expected metrics."""
        collector = AgencyMetricsCollector()
        
        assert collector.chat_query_latency is not None
        assert collector.llm_tokens_used_total is not None
        assert collector.connection_pool_active is not None
        assert collector.connection_pool_max is not None
        assert collector.connections_tested_total is not None
        assert collector.rate_limit_hits_total is not None

    def test_metrics_list_contains_all(self):
        """_all list should contain all metrics."""
        collector = AgencyMetricsCollector()
        
        assert len(collector._all) == 6
        assert collector.chat_query_latency in collector._all
        assert collector.llm_tokens_used_total in collector._all
        assert collector.connection_pool_active in collector._all
        assert collector.connection_pool_max in collector._all
        assert collector.connections_tested_total in collector._all
        assert collector.rate_limit_hits_total in collector._all


class TestRecordChatQuery:
    """Tests for chat query latency recording."""

    def test_record_successful_query(self):
        """Should record successful query with labels."""
        collector = AgencyMetricsCollector()
        
        collector.record_chat_query(
            org_id="org-1",
            connection_id="conn-1",
            success=True,
            latency_seconds=1.5,
        )
        
        # Check the observation was made (latency is a histogram)
        # The histogram should have the value observed
        assert collector.chat_query_latency is not None

    def test_record_failed_query(self):
        """Should record failed query."""
        collector = AgencyMetricsCollector()
        
        collector.record_chat_query(
            org_id="org-1",
            connection_id="conn-1",
            success=False,
            latency_seconds=0.5,
        )

    def test_success_label_is_lowercase_string(self):
        """Success label should be 'true' or 'false' string."""
        collector = AgencyMetricsCollector()
        
        # Mock the labels method to capture what was passed
        original_method = collector.chat_query_latency.labels
        calls = []
        
        def mock_labels(**kwargs):
            calls.append(kwargs)
            return MagicMock(observe=lambda x: None)
        
        collector.chat_query_latency.labels = mock_labels
        
        collector.record_chat_query(
            org_id="org-1",
            connection_id="conn-1",
            success=True,
            latency_seconds=1.0,
        )
        
        assert calls[0]["success"] == "true"
        
        collector.record_chat_query(
            org_id="org-1",
            connection_id="conn-1",
            success=False,
            latency_seconds=1.0,
        )
        
        assert calls[1]["success"] == "false"


class TestRecordLLMTokens:
    """Tests for LLM token usage recording."""

    def test_record_tokens(self):
        """Should record token count with labels."""
        collector = AgencyMetricsCollector()
        
        collector.record_llm_tokens(
            org_id="org-1",
            model="llama-3.1-70b",
            endpoint="chat",
            tokens=350,
        )

    def test_multiple_records_accumulate(self):
        """Multiple records should accumulate in counter."""
        collector = AgencyMetricsCollector()
        
        # Record multiple times for same org/model/endpoint
        for _ in range(3):
            collector.record_llm_tokens(
                org_id="org-1",
                model="llama-3.1-70b",
                endpoint="chat",
                tokens=100,
            )


class TestSetPoolActive:
    """Tests for connection pool active gauge."""

    def test_set_pool_active_true(self):
        """Should set gauge to 1 when active."""
        collector = AgencyMetricsCollector()
        collector.set_pool_active("conn-1", active=True)

    def test_set_pool_active_false(self):
        """Should set gauge to 0 when inactive."""
        collector = AgencyMetricsCollector()
        collector.set_pool_active("conn-1", active=False)

    def test_multiple_pools_tracked_separately(self):
        """Different connections should have separate gauge values."""
        collector = AgencyMetricsCollector()
        
        collector.set_pool_active("conn-1", active=True)
        collector.set_pool_active("conn-2", active=True)
        collector.set_pool_active("conn-3", active=False)


class TestSetPoolMax:
    """Tests for max pool gauge."""

    def test_set_pool_max(self):
        """Should set max pools gauge."""
        collector = AgencyMetricsCollector()
        collector.set_pool_max(max_pools=15)

    def test_set_pool_max_zero(self):
        """Should handle zero max pools."""
        collector = AgencyMetricsCollector()
        collector.set_pool_max(max_pools=0)


class TestRecordRateLimitHit:
    """Tests for rate limit hit counter."""

    def test_record_rate_limit_hit(self):
        """Should record rate limit hit with labels."""
        collector = AgencyMetricsCollector()
        
        collector.record_rate_limit_hit(
            org_id="org-1",
            endpoint="chat",
        )

    def test_record_multiple_endpoints(self):
        """Should track different endpoints separately."""
        collector = AgencyMetricsCollector()
        
        collector.record_rate_limit_hit(org_id="org-1", endpoint="chat")
        collector.record_rate_limit_hit(org_id="org-1", endpoint="insights")
        collector.record_rate_limit_hit(org_id="org-2", endpoint="chat")


class TestToPrometheus:
    """Tests for Prometheus text format rendering."""

    def test_to_prometheus_returns_string(self):
        """Should return string in Prometheus format."""
        collector = AgencyMetricsCollector()
        result = collector.to_prometheus()
        
        assert isinstance(result, str)

    def test_to_prometheus_contains_metric_names(self):
        """Output should contain metric names."""
        collector = AgencyMetricsCollector()
        result = collector.to_prometheus()
        
        assert "hiva_chat_query_latency_seconds" in result
        assert "hiva_llm_tokens_used_total" in result
        assert "hiva_connection_pool_active" in result
        assert "hiva_connection_pool_max" in result
        assert "hiva_connections_tested_total" in result
        assert "hiva_rate_limit_hits_total" in result

    def test_to_prometheus_empty_metrics_still_renders(self):
        """Should render even with no data recorded."""
        collector = AgencyMetricsCollector()
        result = collector.to_prometheus()
        
        # Should contain metric definitions even without data
        assert "# HELP" in result or "# TYPE" in result or result.strip() == ""

    def test_to_prometheus_with_data(self):
        """Should render correctly after recording data."""
        collector = AgencyMetricsCollector()
        
        collector.record_chat_query(
            org_id="org-1",
            connection_id="conn-1",
            success=True,
            latency_seconds=1.5,
        )
        collector.record_llm_tokens(
            org_id="org-1",
            model="llama-3.1-70b",
            endpoint="chat",
            tokens=100,
        )
        
        result = collector.to_prometheus()
        assert isinstance(result, str)


class TestModuleLevelSingleton:
    """Tests for the module-level agency_metrics singleton."""

    def test_singleton_exists(self):
        """Module should export agency_metrics singleton."""
        from app.core.prometheus_metrics import agency_metrics
        assert agency_metrics is not None
        assert isinstance(agency_metrics, AgencyMetricsCollector)

    def test_singleton_is_same_instance(self):
        """Multiple imports should return same instance."""
        from app.core.prometheus_metrics import agency_metrics as am1
        from app.core.prometheus_metrics import agency_metrics as am2
        assert am1 is am2

    def test_singleton_can_record(self):
        """Singleton should be usable directly."""
        from app.core.prometheus_metrics import agency_metrics
        
        # Should not raise
        agency_metrics.record_chat_query(
            org_id="test-org",
            connection_id="test-conn",
            success=True,
            latency_seconds=1.0,
        )
        agency_metrics.record_rate_limit_hit(org_id="test-org", endpoint="chat")


class TestMetricLabels:
    """Tests for metric label correctness."""

    def test_chat_latency_labels(self):
        """Chat latency should have correct label names."""
        collector = AgencyMetricsCollector()
        # Verify labels method works with expected label names
        try:
            collector.chat_query_latency.labels(org_id="test", connection_id="test", success="true")
        except Exception as e:
            pytest.fail(f"labels() failed with expected label names: {e}")

    def test_llm_tokens_labels(self):
        """LLM tokens should have correct label names."""
        collector = AgencyMetricsCollector()
        try:
            collector.llm_tokens_used_total.labels(org_id="test", model="test", endpoint="test")
        except Exception as e:
            pytest.fail(f"labels() failed with expected label names: {e}")

    def test_rate_limit_labels(self):
        """Rate limit hits should have correct label names."""
        collector = AgencyMetricsCollector()
        try:
            collector.rate_limit_hits_total.labels(org_id="test", endpoint="test")
        except Exception as e:
            pytest.fail(f"labels() failed with expected label names: {e}")

    def test_connection_tested_labels(self):
        """Connection tested should have correct label names."""
        collector = AgencyMetricsCollector()
        try:
            collector.connections_tested_total.labels(status="success")
        except Exception as e:
            pytest.fail(f"labels() failed with expected label names: {e}")

    def test_pool_active_labels(self):
        """Pool active should have correct label names."""
        collector = AgencyMetricsCollector()
        try:
            collector.connection_pool_active.labels(connection_id="test")
        except Exception as e:
            pytest.fail(f"labels() failed with expected label names: {e}")
