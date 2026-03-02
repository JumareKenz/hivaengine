"""
Tests for connection health monitor background task.

Covers:
- monitor_all_connections() full flow
- Test result persistence
- Alert triggering on failure threshold
- Metrics recording
- Pool eviction after test
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch, call

from app.services.connection_health_monitor import (
    monitor_all_connections,
    _test_one,
    _send_alert,
    _record_metric,
    _FAILURE_THRESHOLD_DEFAULT,
)


class TestMonitorAllConnections:
    """Tests for the main health monitoring loop."""

    @pytest.mark.asyncio
    async def test_no_connections_returns_zero(self):
        """Empty connection list should return zero counts."""
        mock_repo = MagicMock()
        mock_repo.list_all_active_for_monitoring = AsyncMock(return_value=[])
        
        mock_pool = MagicMock()
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            result = await monitor_all_connections(
                platform_pool=mock_pool,
                connection_manager=MagicMock(),
            )
        
        assert result["total"] == 0
        assert result["success"] == 0
        assert result["failure"] == 0
        assert result["alerts_sent"] == 0

    @pytest.mark.asyncio
    async def test_all_connections_success(self):
        """All connections healthy should report all success."""
        connections = [
            {"id": "conn-1", "org_id": "org-1", "display_name": "DB 1"},
            {"id": "conn-2", "org_id": "org-1", "display_name": "DB 2"},
        ]
        
        mock_repo = MagicMock()
        mock_repo.list_all_active_for_monitoring = AsyncMock(return_value=connections)
        mock_repo.update_health_check = AsyncMock(return_value={"consecutive_test_failures": 0})
        
        mock_mgr = MagicMock()
        mock_mgr.test_connection_by_row = AsyncMock(return_value={
            "success": True,
            "latency_ms": 50,
            "message": "OK",
        })
        mock_mgr.evict_pool = AsyncMock()
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            with patch("app.services.connection_health_monitor._record_metric"):
                result = await monitor_all_connections(
                    platform_pool=MagicMock(),
                    connection_manager=mock_mgr,
                )
        
        assert result["total"] == 2
        assert result["success"] == 2
        assert result["failure"] == 0
        assert result["alerts_sent"] == 0

    @pytest.mark.asyncio
    async def test_all_connections_failure(self):
        """All connections failing should report all failure."""
        connections = [
            {"id": "conn-1", "org_id": "org-1", "display_name": "DB 1"},
        ]
        
        mock_repo = MagicMock()
        mock_repo.list_all_active_for_monitoring = AsyncMock(return_value=connections)
        mock_repo.update_health_check = AsyncMock(return_value={"consecutive_test_failures": 1})
        
        mock_mgr = MagicMock()
        mock_mgr.test_connection_by_row = AsyncMock(return_value={
            "success": False,
            "message": "Connection refused",
        })
        mock_mgr.evict_pool = AsyncMock()
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            with patch("app.services.connection_health_monitor._record_metric"):
                result = await monitor_all_connections(
                    platform_pool=MagicMock(),
                    connection_manager=mock_mgr,
                )
        
        assert result["total"] == 1
        assert result["success"] == 0
        assert result["failure"] == 1

    @pytest.mark.asyncio
    async def test_mixed_success_failure(self):
        """Mixed results should be tracked correctly."""
        connections = [
            {"id": "conn-1", "org_id": "org-1", "display_name": "DB 1"},
            {"id": "conn-2", "org_id": "org-1", "display_name": "DB 2"},
            {"id": "conn-3", "org_id": "org-2", "display_name": "DB 3"},
        ]
        
        mock_repo = MagicMock()
        mock_repo.list_all_active_for_monitoring = AsyncMock(return_value=connections)
        mock_repo.update_health_check = AsyncMock(side_effect=[
            {"consecutive_test_failures": 0},  # Success
            {"consecutive_test_failures": 0},  # Success
            {"consecutive_test_failures": 1},  # Failure
        ])
        
        mock_mgr = MagicMock()
        mock_mgr.test_connection_by_row = AsyncMock(side_effect=[
            {"success": True, "latency_ms": 50, "message": "OK"},
            {"success": True, "latency_ms": 60, "message": "OK"},
            {"success": False, "message": "Timeout"},
        ])
        mock_mgr.evict_pool = AsyncMock()
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            with patch("app.services.connection_health_monitor._record_metric"):
                result = await monitor_all_connections(
                    platform_pool=MagicMock(),
                    connection_manager=mock_mgr,
                )
        
        assert result["total"] == 3
        assert result["success"] == 2
        assert result["failure"] == 1

    @pytest.mark.asyncio
    async def test_alert_sent_on_threshold_reached(self):
        """Alert should be sent when consecutive failures reach threshold."""
        connections = [
            {"id": "conn-1", "org_id": "org-1", "display_name": "DB 1"},
        ]
        
        mock_repo = MagicMock()
        mock_repo.list_all_active_for_monitoring = AsyncMock(return_value=connections)
        mock_repo.update_health_check = AsyncMock(return_value={
            "consecutive_test_failures": _FAILURE_THRESHOLD_DEFAULT  # Threshold reached
        })
        
        mock_mgr = MagicMock()
        mock_mgr.test_connection_by_row = AsyncMock(return_value={
            "success": False,
            "message": "Connection refused",
        })
        mock_mgr.evict_pool = AsyncMock()
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            with patch("app.services.connection_health_monitor._record_metric"):
                with patch("app.services.connection_health_monitor._send_alert", new_callable=AsyncMock) as mock_alert:
                    mock_alert.return_value = True
                    result = await monitor_all_connections(
                        platform_pool=MagicMock(),
                        connection_manager=mock_mgr,
                    )
        
        assert result["alerts_sent"] == 1
        mock_alert.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_alert_below_threshold(self):
        """No alert should be sent when below failure threshold."""
        connections = [
            {"id": "conn-1", "org_id": "org-1", "display_name": "DB 1"},
        ]
        
        mock_repo = MagicMock()
        mock_repo.list_all_active_for_monitoring = AsyncMock(return_value=connections)
        mock_repo.update_health_check = AsyncMock(return_value={
            "consecutive_test_failures": _FAILURE_THRESHOLD_DEFAULT - 1  # Below threshold
        })
        
        mock_mgr = MagicMock()
        mock_mgr.test_connection_by_row = AsyncMock(return_value={
            "success": False,
            "message": "Connection refused",
        })
        mock_mgr.evict_pool = AsyncMock()
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            with patch("app.services.connection_health_monitor._record_metric"):
                with patch("app.services.connection_health_monitor._send_alert", new_callable=AsyncMock) as mock_alert:
                    result = await monitor_all_connections(
                        platform_pool=MagicMock(),
                        connection_manager=mock_mgr,
                    )
        
        assert result["alerts_sent"] == 0
        mock_alert.assert_not_called()

    @pytest.mark.asyncio
    async def test_pools_evicted_after_test(self):
        """Pools should be evicted after health check."""
        connections = [
            {"id": "conn-1", "org_id": "org-1", "display_name": "DB 1"},
            {"id": "conn-2", "org_id": "org-2", "display_name": "DB 2"},
        ]
        
        mock_repo = MagicMock()
        mock_repo.list_all_active_for_monitoring = AsyncMock(return_value=connections)
        mock_repo.update_health_check = AsyncMock(return_value={"consecutive_test_failures": 0})
        
        mock_mgr = MagicMock()
        mock_mgr.test_connection_by_row = AsyncMock(return_value={
            "success": True,
            "latency_ms": 50,
            "message": "OK",
        })
        mock_mgr.evict_pool = AsyncMock()
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            with patch("app.services.connection_health_monitor._record_metric"):
                await monitor_all_connections(
                    platform_pool=MagicMock(),
                    connection_manager=mock_mgr,
                )
        
        # Should evict pool for each connection
        assert mock_mgr.evict_pool.call_count == 2
        mock_mgr.evict_pool.assert_has_calls([call("conn-1"), call("conn-2")])

    @pytest.mark.asyncio
    async def test_db_fetch_error_handled_gracefully(self):
        """DB fetch error should return zero counts, not crash."""
        mock_repo = MagicMock()
        mock_repo.list_all_active_for_monitoring = AsyncMock(side_effect=Exception("DB error"))
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            result = await monitor_all_connections(
                platform_pool=MagicMock(),
                connection_manager=MagicMock(),
            )
        
        assert result["total"] == 0
        assert result["success"] == 0
        assert result["failure"] == 0
        assert result["alerts_sent"] == 0

    @pytest.mark.asyncio
    async def test_platform_pool_not_available_uses_singleton(self):
        """When platform_pool=None, should try to get singleton."""
        with patch("app.core.platform_db.get_platform_db") as mock_get_db:
            mock_get_db.return_value = MagicMock()
            mock_repo = MagicMock()
            mock_repo.list_all_active_for_monitoring = AsyncMock(return_value=[])
            
            with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
                await monitor_all_connections(
                    platform_pool=None,
                    connection_manager=MagicMock(),
                )
        
        mock_get_db.assert_called_once()

    @pytest.mark.asyncio
    async def test_connection_manager_not_available_uses_singleton(self):
        """When connection_manager=None, should try to get singleton."""
        with patch("app.core.connection_manager.get_connection_manager") as mock_get_mgr:
            mock_get_mgr.return_value = MagicMock()
            mock_repo = MagicMock()
            mock_repo.list_all_active_for_monitoring = AsyncMock(return_value=[])
            
            with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
                await monitor_all_connections(
                    platform_pool=MagicMock(),
                    connection_manager=None,
                )
        
        mock_get_mgr.assert_called_once()

    @pytest.mark.asyncio
    async def test_custom_failure_threshold(self):
        """Custom failure threshold should be respected."""
        connections = [
            {"id": "conn-1", "org_id": "org-1", "display_name": "DB 1"},
        ]
        
        mock_repo = MagicMock()
        mock_repo.list_all_active_for_monitoring = AsyncMock(return_value=connections)
        mock_repo.update_health_check = AsyncMock(return_value={
            "consecutive_test_failures": 5  # Above custom threshold of 3
        })
        
        mock_mgr = MagicMock()
        mock_mgr.test_connection_by_row = AsyncMock(return_value={
            "success": False,
            "message": "Connection refused",
        })
        mock_mgr.evict_pool = AsyncMock()
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            with patch("app.services.connection_health_monitor._record_metric"):
                with patch("app.services.connection_health_monitor._send_alert", new_callable=AsyncMock) as mock_alert:
                    await monitor_all_connections(
                        platform_pool=MagicMock(),
                        connection_manager=mock_mgr,
                        failure_threshold=3,
                    )
        
        mock_alert.assert_called_once()


class TestTestOne:
    """Tests for the single connection test wrapper."""

    @pytest.mark.asyncio
    async def test_test_one_success(self):
        """Successful test should return success result."""
        mock_mgr = MagicMock()
        mock_mgr.test_connection_by_row = AsyncMock(return_value={
            "success": True,
            "latency_ms": 50,
            "message": "OK",
        })
        
        result = await _test_one(mock_mgr, {"id": "conn-1"}, "org-1")
        
        assert result["success"] is True
        assert result["latency_ms"] == 50

    @pytest.mark.asyncio
    async def test_test_one_timeout(self):
        """Timeout should be handled gracefully."""
        mock_mgr = MagicMock()
        mock_mgr.test_connection_by_row = AsyncMock(side_effect=TimeoutError())
        
        result = await _test_one(mock_mgr, {"id": "conn-1"}, "org-1")
        
        assert result["success"] is False
        assert "timed out" in result["message"].lower()

    @pytest.mark.asyncio
    async def test_test_one_exception(self):
        """Exception should be caught and returned as failure."""
        mock_mgr = MagicMock()
        mock_mgr.test_connection_by_row = AsyncMock(side_effect=Exception("DB error"))
        
        result = await _test_one(mock_mgr, {"id": "conn-1"}, "org-1")
        
        assert result["success"] is False
        assert "DB error" in result["message"]


class TestSendAlert:
    """Tests for the Telegram alert sender."""

    @pytest.mark.asyncio
    async def test_alert_sent_when_telegram_configured(self):
        """Alert should be sent when Telegram is configured."""
        mock_tg = MagicMock()
        mock_tg.send_alert = AsyncMock()
        
        with patch("app.core.telegram_alerts.get_telegram_manager", return_value=mock_tg):
            result = await _send_alert(
                org_id="org-1",
                conn_id="conn-1",
                display_name="Test DB",
                error="Connection refused",
                consecutive=3,
            )
        
        assert result is True
        mock_tg.send_alert.assert_called_once()
        # Verify message contains key info
        call_args = mock_tg.send_alert.call_args
        assert "org-1" in call_args[1]["message"]
        assert "Test DB" in call_args[1]["message"]
        assert "Connection refused" in call_args[1]["message"]
        assert call_args[1]["severity"] == "HIGH"

    @pytest.mark.asyncio
    async def test_no_alert_when_telegram_not_configured(self):
        """No alert when Telegram not configured."""
        with patch("app.core.telegram_alerts.get_telegram_manager", return_value=None):
            result = await _send_alert(
                org_id="org-1",
                conn_id="conn-1",
                display_name="Test DB",
                error="Connection refused",
                consecutive=3,
            )
        
        assert result is False

    @pytest.mark.asyncio
    async def test_no_alert_on_telegram_error(self):
        """Alert failure should not crash, returns False."""
        mock_tg = MagicMock()
        mock_tg.send_alert = AsyncMock(side_effect=Exception("Network error"))
        
        with patch("app.core.telegram_alerts.get_telegram_manager", return_value=mock_tg):
            result = await _send_alert(
                org_id="org-1",
                conn_id="conn-1",
                display_name="Test DB",
                error="Connection refused",
                consecutive=3,
            )
        
        assert result is False

    @pytest.mark.asyncio
    async def test_error_message_truncated(self):
        """Long error messages should be truncated in alert."""
        mock_tg = MagicMock()
        mock_tg.send_alert = AsyncMock()
        
        long_error = "Error: " + "x" * 500  # Very long error
        
        with patch("app.core.telegram_alerts.get_telegram_manager", return_value=mock_tg):
            await _send_alert(
                org_id="org-1",
                conn_id="conn-1",
                display_name="Test DB",
                error=long_error,
                consecutive=3,
            )
        
        call_args = mock_tg.send_alert.call_args
        # Error should be truncated to 200 chars
        assert len(call_args[1]["message"]) < 400


class TestRecordMetric:
    """Tests for prometheus metric recording."""

    def test_record_success_metric(self):
        """Success should increment success counter."""
        mock_counter = MagicMock()
        mock_metrics = MagicMock()
        mock_metrics.connections_tested_total = mock_counter
        
        # Patch at the import location in prometheus_metrics module
        with patch("app.core.prometheus_metrics.agency_metrics", mock_metrics):
            _record_metric(success=True)
        
        # Verify labels was called with correct status
        mock_counter.labels.assert_called_once_with(status="success")

    def test_record_failure_metric(self):
        """Failure should increment failure counter."""
        mock_counter = MagicMock()
        mock_metrics = MagicMock()
        mock_metrics.connections_tested_total = mock_counter
        
        with patch("app.core.prometheus_metrics.agency_metrics", mock_metrics):
            _record_metric(success=False)
        
        mock_counter.labels.assert_called_once_with(status="failure")

    def test_metric_error_ignored(self):
        """Metric recording errors should be silently ignored."""
        mock_metrics = MagicMock()
        mock_metrics.connections_tested_total.labels.side_effect = Exception("Metric error")
        
        with patch("app.core.prometheus_metrics.agency_metrics", mock_metrics):
            # Should not raise
            _record_metric(success=True)

    def test_no_metrics_module_no_error(self):
        """Missing metrics module should not cause error."""
        # Test that the try/except in _record_metric handles import errors
        with patch("app.core.prometheus_metrics.agency_metrics", None):
            # Should not raise
            _record_metric(success=True)
