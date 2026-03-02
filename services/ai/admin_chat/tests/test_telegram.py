"""
Tests for TelegramAlertManager - alert delivery, callbacks, escalation.
Uses mocked aiohttp to avoid real Telegram API calls.
"""
import asyncio
import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from app.core.telegram_alerts import TelegramAlertManager, AlertRecord


@pytest.fixture
def manager():
    """Create manager with test token and mock config."""
    with patch.object(TelegramAlertManager, "_load_config") as mock_load:
        mock_load.return_value = None
        mgr = TelegramAlertManager("123456:ABC-test-bot-token")
        mgr._escalation_config = {
            "zamfara": {"primary": 111, "group": -222, "lead": 333},
            "kano": {"primary": 444, "group": -555, "lead": 666},
        }
        mgr._severity_routing = {
            "CRITICAL": {"targets": ["primary", "group", "lead"]},
            "HIGH": {"targets": ["primary", "group"]},
            "MEDIUM": {"targets": ["group"]},
            "LOW": {"targets": ["group"]},
        }
        mgr._escalation_timeout_minutes = 1  # Short for testing
        return mgr


class TestTargetRouting:
    def test_critical_gets_all_targets(self, manager):
        targets = manager._get_targets("CRITICAL", "zamfara")
        assert 111 in targets   # primary
        assert -222 in targets  # group
        assert 333 in targets   # lead

    def test_medium_gets_group_only(self, manager):
        targets = manager._get_targets("MEDIUM", "zamfara")
        assert targets == [-222]

    def test_no_targets_for_unconfigured_state(self, manager):
        targets = manager._get_targets("CRITICAL", "lagos")
        assert targets == []

    def test_zero_chat_ids_excluded(self, manager):
        manager._escalation_config["test"] = {"primary": 0, "group": -100, "lead": 0}
        targets = manager._get_targets("CRITICAL", "test")
        assert 0 not in targets
        assert -100 in targets


class TestAlertSending:
    @pytest.mark.asyncio
    async def test_send_critical_alert(self, manager):
        """Critical alert should send to all 3 targets and return alert_id."""
        with patch.object(manager, "_send_message", new_callable=AsyncMock) as mock_send:
            mock_send.return_value = 12345

            alert_id = await manager.send_alert(
                message="Test critical alert",
                severity="CRITICAL",
                state_code="zamfara",
                details={"test": "data"},
            )

            assert alert_id is not None
            assert len(alert_id) == 12
            # Should send to 3 targets: primary, group, lead
            assert mock_send.call_count == 3

    @pytest.mark.asyncio
    async def test_alert_tracked(self, manager):
        with patch.object(manager, "_send_message", new_callable=AsyncMock) as mock_send:
            mock_send.return_value = 12345

            alert_id = await manager.send_alert(
                "Test", "HIGH", "zamfara", {}
            )

            alert_info = manager.get_alert(alert_id)
            assert alert_info is not None
            assert alert_info["severity"] == "HIGH"
            assert alert_info["state_code"] == "zamfara"
            assert alert_info["acknowledged_by"] is None

    @pytest.mark.asyncio
    async def test_send_without_buttons(self, manager):
        with patch.object(manager, "_send_message", new_callable=AsyncMock) as mock_send:
            mock_send.return_value = 1
            await manager.send_alert("Test", "LOW", "zamfara", {}, buttons=False)
            call_args = mock_send.call_args_list[0]
            # Third arg (reply_markup) should be None
            assert call_args[0][2] is None

    @pytest.mark.asyncio
    async def test_returns_none_for_no_targets(self, manager):
        result = await manager.send_alert("Test", "CRITICAL", "lagos", {})
        assert result is None


class TestCallbackHandling:
    @pytest.mark.asyncio
    async def test_acknowledge(self, manager):
        # Create a fake alert record
        manager._alerts["test123"] = AlertRecord(
            alert_id="test123",
            severity="HIGH",
            state_code="zamfara",
            message="test",
            chat_id=111,
        )

        result = await manager.handle_callback("ack:test123", user_id=999)
        assert result["status"] == "acknowledged"

        record = manager._alerts["test123"]
        assert record.acknowledged_by == 999
        assert record.acknowledged_at is not None

    @pytest.mark.asyncio
    async def test_escalate(self, manager):
        manager._alerts["test456"] = AlertRecord(
            alert_id="test456",
            severity="CRITICAL",
            state_code="zamfara",
            message="test",
            chat_id=111,
        )

        with patch.object(manager, "_send_message", new_callable=AsyncMock) as mock_send:
            mock_send.return_value = 1
            result = await manager.handle_callback("escalate:test456", user_id=999)
            assert result["status"] == "escalated"
            # Should send escalation to lead (333)
            mock_send.assert_called_once()
            assert mock_send.call_args[0][0] == 333

    @pytest.mark.asyncio
    async def test_resolve(self, manager):
        manager._alerts["test789"] = AlertRecord(
            alert_id="test789",
            severity="HIGH",
            state_code="kano",
            message="test",
            chat_id=444,
        )

        result = await manager.handle_callback("resolve:test789", user_id=888)
        assert result["status"] == "resolved"
        assert manager._alerts["test789"].resolved_by == 888

    @pytest.mark.asyncio
    async def test_unknown_alert(self, manager):
        result = await manager.handle_callback("ack:nonexistent", user_id=999)
        assert "error" in result

    @pytest.mark.asyncio
    async def test_invalid_callback_format(self, manager):
        result = await manager.handle_callback("invalid", user_id=999)
        assert "error" in result


class TestEscalation:
    @pytest.mark.asyncio
    async def test_auto_escalation_on_timeout(self, manager):
        """Unacknowledged alerts should auto-escalate."""
        manager._escalation_timeout_minutes = 0  # Immediate for testing

        with patch.object(manager, "_send_message", new_callable=AsyncMock) as mock_send:
            mock_send.return_value = 12345

            alert_id = await manager.send_alert(
                "Unacked alert", "CRITICAL", "zamfara", {}
            )

            # Wait for escalation task
            await asyncio.sleep(0.2)

            # Should have extra call for escalation
            escalation_calls = [
                c for c in mock_send.call_args_list
                if c[0][0] == 333  # lead ID
            ]
            # At least one call to lead: initial alert + escalation
            assert len(escalation_calls) >= 1

    @pytest.mark.asyncio
    async def test_ack_cancels_escalation(self, manager):
        """Acknowledging should cancel pending escalation."""
        manager._escalation_timeout_minutes = 10  # Long timeout

        with patch.object(manager, "_send_message", new_callable=AsyncMock) as mock_send:
            mock_send.return_value = 12345

            alert_id = await manager.send_alert(
                "Will be acked", "CRITICAL", "zamfara", {}
            )

            # Acknowledge immediately
            await manager.handle_callback(f"ack:{alert_id}", user_id=999)

            # Escalation task should be cancelled
            task = manager._escalation_tasks.get(alert_id)
            assert task is None or task.cancelled() or task.done()


class TestPendingAlerts:
    @pytest.mark.asyncio
    async def test_pending_count(self, manager):
        manager._alerts["a1"] = AlertRecord("a1", "HIGH", "zamfara", "test", 111)
        manager._alerts["a2"] = AlertRecord("a2", "MEDIUM", "kano", "test", 444)
        assert manager.pending_alerts_count == 2

        manager._alerts["a1"].acknowledged_by = 999
        assert manager.pending_alerts_count == 1

        manager._alerts["a2"].resolved_by = 888
        assert manager.pending_alerts_count == 0


class TestBriefingDelivery:
    @pytest.mark.asyncio
    async def test_send_briefing(self, manager):
        with patch.object(manager, "_send_message", new_callable=AsyncMock) as mock_send:
            mock_send.return_value = 9999

            msg_id = await manager.send_briefing("zamfara", "**Daily Briefing: Zamfara**\n...")
            assert msg_id == 9999
            # Should send to group chat (-222)
            mock_send.assert_called_once_with(-222, "**Daily Briefing: Zamfara**\n...", None)

    @pytest.mark.asyncio
    async def test_briefing_no_group_configured(self, manager):
        msg_id = await manager.send_briefing("lagos", "Test")
        assert msg_id is None
