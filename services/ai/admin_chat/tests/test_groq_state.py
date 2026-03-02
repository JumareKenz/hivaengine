"""
Tests for StateGroqManager - per-state API key management with budget tracking.
"""
import pytest
from unittest.mock import patch, AsyncMock, MagicMock
from app.core.groq_state_manager import (
    StateGroqManager,
    StateGroqClient,
    StateGroqConfig,
    UsageRecord,
)


@pytest.fixture
def zamfara_config():
    return StateGroqConfig(
        state_code="zamfara",
        api_key="gsk_zamfara_test_key_abc",
        monthly_budget_usd=100.0,
        requests_per_minute=100,
    )


@pytest.fixture
def kano_config():
    return StateGroqConfig(
        state_code="kano",
        api_key="gsk_kano_test_key_xyz",
        monthly_budget_usd=200.0,
        requests_per_minute=150,
    )


class TestStateGroqConfig:
    def test_per_state_keys_are_isolated(self, zamfara_config, kano_config):
        """Each state must have its own API key."""
        assert zamfara_config.api_key != kano_config.api_key
        assert zamfara_config.state_code == "zamfara"
        assert kano_config.state_code == "kano"


class TestUsageRecord:
    def test_rate_limit_under(self):
        usage = UsageRecord()
        assert usage.check_rate_limit(100) is True

    def test_rate_limit_exceeded(self):
        usage = UsageRecord()
        usage.minute_requests = 100
        assert usage.check_rate_limit(100) is False

    def test_rate_limit_resets_after_minute(self):
        import time
        usage = UsageRecord()
        usage.minute_requests = 100
        usage.minute_window_start = time.time() - 61
        assert usage.check_rate_limit(100) is True


class TestStateGroqClient:
    @pytest.mark.asyncio
    async def test_budget_enforcement(self, zamfara_config):
        client = StateGroqClient(zamfara_config)
        client.usage.estimated_cost_usd = 100.01  # Over budget

        with pytest.raises(RuntimeError, match="budget exceeded"):
            await client.generate("test prompt")

    @pytest.mark.asyncio
    async def test_generate_success(self, zamfara_config):
        client = StateGroqClient(zamfara_config)

        with patch.object(client, "_call_with_fallback", new_callable=AsyncMock) as mock_call:
            mock_call.return_value = "SELECT COUNT(*) FROM claims"
            result = await client.generate("total claims")
            assert result == "SELECT COUNT(*) FROM claims"
            mock_call.assert_called_once()

    def test_usage_tracking(self, zamfara_config):
        client = StateGroqClient(zamfara_config)
        usage = client.get_usage()
        assert usage["state_code"] == "zamfara"
        assert usage["total_requests"] == 0
        assert usage["monthly_budget_usd"] == 100.0
        assert usage["budget_remaining_usd"] == 100.0


class TestStateGroqManager:
    def test_initialize_with_shared_key(self):
        """When no Vault, falls back to shared GROQ_API_KEY."""
        manager = StateGroqManager()

        mock_scm = MagicMock()
        mock_scm.list_codes.return_value = ["zamfara", "kano", "kaduna"]

        with patch("app.core.groq_state_manager.settings") as mock_settings, \
             patch("app.core.vault_client.get_vault_client", return_value=None), \
             patch("app.core.state_config.state_config_manager", mock_scm):
            mock_settings.GROQ_API_KEY = "gsk_shared_test_key"
            mock_settings.GROQ_PRIMARY_MODEL = None
            mock_settings.GROQ_BASE_URL = "https://api.groq.com/openai/v1"
            mock_settings.LLM_TIMEOUT = 300

            manager.initialize()

        assert manager.is_initialized
        assert manager.state_count == 3
        zam = manager.get_client("zamfara")
        kan = manager.get_client("kano")
        assert zam.config.state_code == "zamfara"
        assert kan.config.state_code == "kano"

    def test_per_state_keys_from_vault(self):
        """With Vault, each state gets its own key."""
        mock_vault = MagicMock()
        mock_vault.get_groq_key.side_effect = lambda code: f"gsk_vault_{code}_key"

        mock_scm = MagicMock()
        mock_scm.list_codes.return_value = ["zamfara", "kano"]

        manager = StateGroqManager()
        with patch("app.core.groq_state_manager.settings") as mock_settings, \
             patch("app.core.vault_client.get_vault_client", return_value=mock_vault), \
             patch("app.core.state_config.state_config_manager", mock_scm):
            mock_settings.GROQ_API_KEY = "gsk_shared_fallback"
            mock_settings.GROQ_PRIMARY_MODEL = None
            mock_settings.GROQ_BASE_URL = "https://api.groq.com/openai/v1"
            mock_settings.LLM_TIMEOUT = 300

            manager.initialize()

        zam = manager.get_client("zamfara")
        kan = manager.get_client("kano")
        assert zam.config.api_key == "gsk_vault_zamfara_key"
        assert kan.config.api_key == "gsk_vault_kano_key"
        assert zam.config.api_key != kan.config.api_key

    def test_unknown_state_raises(self):
        manager = StateGroqManager()
        manager._initialized = True
        with pytest.raises(KeyError, match="lagos"):
            manager.get_client("lagos")

    @pytest.mark.asyncio
    async def test_usage_report(self):
        manager = StateGroqManager()
        manager._clients["zamfara"] = StateGroqClient(StateGroqConfig(
            state_code="zamfara", api_key="test", monthly_budget_usd=100,
        ))
        manager._initialized = True

        report = await manager.get_usage_report()
        assert "zamfara" in report
        assert report["zamfara"]["state_code"] == "zamfara"


class TestBudgetConfigs:
    def test_custom_budgets(self):
        """State configs override default budgets."""
        manager = StateGroqManager()
        state_configs = {
            "zamfara": {"budget": 50, "rpm": 80},
            "kano": {"budget": 300, "rpm": 200},
        }

        mock_scm = MagicMock()
        mock_scm.list_codes.return_value = ["zamfara", "kano"]

        with patch("app.core.groq_state_manager.settings") as mock_settings, \
             patch("app.core.vault_client.get_vault_client", return_value=None), \
             patch("app.core.state_config.state_config_manager", mock_scm):
            mock_settings.GROQ_API_KEY = "gsk_test"
            mock_settings.GROQ_PRIMARY_MODEL = None
            mock_settings.GROQ_BASE_URL = "https://api.groq.com/openai/v1"
            mock_settings.LLM_TIMEOUT = 300

            manager.initialize(state_configs)

        zam = manager.get_client("zamfara")
        kan = manager.get_client("kano")
        assert zam.config.monthly_budget_usd == 50
        assert zam.config.requests_per_minute == 80
        assert kan.config.monthly_budget_usd == 300
        assert kan.config.requests_per_minute == 200
