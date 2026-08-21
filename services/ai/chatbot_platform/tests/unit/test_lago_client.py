"""Unit tests for app/services/lago_client.py's usage-event shape.

Confirms every event is emitted under the single stable HIU_CONSUMPTION_METRIC_CODE
regardless of scope/category/action (see the module docstring for why that matters for the
plan design in scripts/lago_billing_setup.py — a single graduated charge over total HIU
volume, not one per action), with the full breakdown preserved as event properties, and that
Lago being unconfigured or unreachable never raises.
"""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from app.services.lago_client import HIU_CONSUMPTION_METRIC_CODE, _post_event, emit_usage_event


class TestPostEvent:
    @pytest.mark.asyncio
    async def test_skips_silently_when_lago_not_configured(self):
        with patch("app.services.lago_client.settings") as mock_settings:
            mock_settings.LAGO_API_URL = None
            mock_settings.LAGO_API_KEY = None
            with patch("httpx.AsyncClient") as mock_client_cls:
                await _post_event("org-1", "dhis2", 4, "ref-1", "analytics_intelligence", "trend_analysis")
        mock_client_cls.assert_not_called()

    @pytest.mark.asyncio
    async def test_sends_a_single_stable_code_with_full_breakdown_as_properties(self):
        mock_client = AsyncMock()
        mock_client.__aenter__.return_value = mock_client
        with patch("app.services.lago_client.settings") as mock_settings:
            mock_settings.LAGO_API_URL = "http://lago_api:3000"
            mock_settings.LAGO_API_KEY = "test-key"
            with patch("httpx.AsyncClient", return_value=mock_client):
                await _post_event("org-1", "dhis2", 4, "ref-1", "analytics_intelligence", "trend_analysis")

        _, kwargs = mock_client.post.call_args
        body = kwargs["json"]["event"]
        assert body["code"] == HIU_CONSUMPTION_METRIC_CODE == "hiu_consumption"
        assert body["external_customer_id"] == "org-1"
        assert body["transaction_id"] == "ref-1"
        assert body["properties"] == {
            "hiu_amount": 4, "scope": "dhis2", "category": "analytics_intelligence", "action": "trend_analysis",
        }
        assert kwargs["headers"]["Authorization"] == "Bearer test-key"

    @pytest.mark.asyncio
    async def test_scope_only_debit_sends_none_category_and_action(self):
        mock_client = AsyncMock()
        mock_client.__aenter__.return_value = mock_client
        with patch("app.services.lago_client.settings") as mock_settings:
            mock_settings.LAGO_API_URL = "http://lago_api:3000"
            mock_settings.LAGO_API_KEY = "test-key"
            with patch("httpx.AsyncClient", return_value=mock_client):
                await _post_event("org-1", "vetting", 10, None, None, None)

        _, kwargs = mock_client.post.call_args
        assert kwargs["json"]["event"]["properties"] == {
            "hiu_amount": 10, "scope": "vetting", "category": None, "action": None,
        }

    @pytest.mark.asyncio
    async def test_network_failure_is_swallowed_not_raised(self):
        with patch("app.services.lago_client.settings") as mock_settings:
            mock_settings.LAGO_API_URL = "http://lago_api:3000"
            mock_settings.LAGO_API_KEY = "test-key"
            with patch("httpx.AsyncClient", side_effect=RuntimeError("connection refused")):
                await _post_event("org-1", "dhis2", 4, None, None, None)  # must not raise


class TestEmitUsageEvent:
    def test_schedules_a_task_without_awaiting(self):
        async def _run():
            with patch("app.services.lago_client._post_event", new_callable=AsyncMock) as mock_post:
                emit_usage_event("org-1", "dhis2", 4, reference="ref-1", category="cat", action="act")
                await asyncio.sleep(0)  # let the scheduled task run
            mock_post.assert_called_once_with("org-1", "dhis2", 4, "ref-1", "cat", "act")

        asyncio.run(_run())

    def test_no_running_event_loop_is_skipped_not_raised(self):
        emit_usage_event("org-1", "dhis2", 4)  # called from sync context — must not raise
