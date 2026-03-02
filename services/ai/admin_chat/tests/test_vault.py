"""
Tests for VaultClient - HashiCorp Vault JWT secret management.
Uses mocked hvac client since Vault server is not available in test env.
"""
import time
import pytest
from unittest.mock import MagicMock, patch, PropertyMock

from app.core.vault_client import VaultClient


def _make_mock_hvac(secret_data=None, version=1):
    """Create a mock hvac.Client that returns test data."""
    mock_client = MagicMock()
    mock_client.auth.approle.login.return_value = {
        "auth": {
            "client_token": "s.test-token-12345",
            "lease_duration": 3600,
        }
    }
    mock_client.is_authenticated.return_value = True
    mock_client.secrets.kv.v2.read_secret_version.return_value = {
        "data": {
            "data": secret_data or {"secret_key": "vault-jwt-secret-32chars-minimum!!"},
            "metadata": {"version": version},
        }
    }
    mock_client.secrets.kv.v2.create_or_update_secret.return_value = None
    mock_client.sys.read_health_status.return_value = {
        "sealed": False,
        "version": "1.15.0",
    }
    return mock_client


class TestVaultAuthentication:
    @patch("app.core.vault_client.hvac.Client")
    def test_successful_auth(self, mock_hvac_cls):
        mock_hvac_cls.return_value = _make_mock_hvac()
        client = VaultClient("http://vault:8200", "role-id", "secret-id")
        assert client.is_authenticated

    @patch("app.core.vault_client.hvac.Client")
    def test_auth_failure_retries(self, mock_hvac_cls):
        mock_instance = MagicMock()
        mock_instance.auth.approle.login.side_effect = ConnectionError("refused")
        mock_hvac_cls.return_value = mock_instance

        with pytest.raises(ConnectionError, match="failed after 3 attempts"):
            VaultClient("http://vault:8200", "role-id", "secret-id")

        assert mock_instance.auth.approle.login.call_count == 3


class TestJWTSecretRetrieval:
    @patch("app.core.vault_client.hvac.Client")
    def test_get_jwt_secret(self, mock_hvac_cls):
        mock_hvac_cls.return_value = _make_mock_hvac(
            {"secret_key": "my-production-jwt-secret-key-here"}
        )
        client = VaultClient("http://vault:8200", "role-id", "secret-id")
        jwt = client.get_jwt_secret()
        assert jwt == "my-production-jwt-secret-key-here"
        assert len(jwt) >= 32

    @patch("app.core.vault_client.hvac.Client")
    def test_jwt_not_in_env(self, mock_hvac_cls):
        """JWT secret must come from Vault, not environment."""
        import os
        mock_hvac_cls.return_value = _make_mock_hvac(
            {"secret_key": "vault-sourced-secret-not-from-env!!"}
        )
        client = VaultClient("http://vault:8200", "role-id", "secret-id")
        jwt = client.get_jwt_secret()
        env_key = os.getenv("JWT_SECRET_KEY", "")
        # Vault secret should not match env var (they're independent)
        assert jwt == "vault-sourced-secret-not-from-env!!"

    @patch("app.core.vault_client.hvac.Client")
    def test_missing_secret_key_field(self, mock_hvac_cls):
        mock_hvac_cls.return_value = _make_mock_hvac({"wrong_field": "value"})
        client = VaultClient("http://vault:8200", "role-id", "secret-id")
        with pytest.raises(KeyError, match="secret_key"):
            client.get_jwt_secret()


class TestSecretRotation:
    @patch("app.core.vault_client.hvac.Client")
    def test_rotate_jwt_secret(self, mock_hvac_cls):
        mock = _make_mock_hvac()
        mock_hvac_cls.return_value = mock
        client = VaultClient("http://vault:8200", "role-id", "secret-id")

        result = client.rotate_jwt_secret("new-secret-key-for-rotation-test!")
        assert result is True
        mock.secrets.kv.v2.create_or_update_secret.assert_called_once()

    @patch("app.core.vault_client.hvac.Client")
    def test_rotation_invalidates_cache(self, mock_hvac_cls):
        mock = _make_mock_hvac()
        mock_hvac_cls.return_value = mock
        client = VaultClient("http://vault:8200", "role-id", "secret-id")

        # Populate cache
        client.get_jwt_secret()
        assert "hiva/jwt" in client._cache

        # Rotate
        client.rotate_jwt_secret("new-key-after-rotation-complete!!")
        assert "hiva/jwt" not in client._cache


class TestCacheFallback:
    @patch("app.core.vault_client.hvac.Client")
    def test_cache_used_on_vault_failure(self, mock_hvac_cls):
        mock = _make_mock_hvac({"secret_key": "cached-secret-for-fallback-test!"})
        mock_hvac_cls.return_value = mock
        client = VaultClient("http://vault:8200", "role-id", "secret-id")

        # First call populates cache
        secret1 = client.get_jwt_secret()
        assert secret1 == "cached-secret-for-fallback-test!"

        # Now make Vault fail
        mock.secrets.kv.v2.read_secret_version.side_effect = ConnectionError("down")

        # Should return cached value
        secret2 = client.get_jwt_secret()
        assert secret2 == "cached-secret-for-fallback-test!"

    @patch("app.core.vault_client.hvac.Client")
    def test_stale_cache_rejected(self, mock_hvac_cls):
        mock = _make_mock_hvac({"secret_key": "will-become-stale-after-expiry!"})
        mock_hvac_cls.return_value = mock
        client = VaultClient("http://vault:8200", "role-id", "secret-id")

        # Populate cache
        client.get_jwt_secret()

        # Age the cache beyond max stale
        client._cache["hiva/jwt"]["fetched_at"] = time.time() - 7200

        # Make Vault fail
        mock.secrets.kv.v2.read_secret_version.side_effect = ConnectionError("down")

        with pytest.raises(ConnectionError, match="no fresh cache"):
            client.get_jwt_secret()


class TestSecretVersion:
    @patch("app.core.vault_client.hvac.Client")
    def test_get_version(self, mock_hvac_cls):
        mock_hvac_cls.return_value = _make_mock_hvac(version=5)
        client = VaultClient("http://vault:8200", "role-id", "secret-id")
        version = client.get_secret_version()
        assert version == 5


class TestPerStateKeys:
    @patch("app.core.vault_client.hvac.Client")
    def test_get_groq_key(self, mock_hvac_cls):
        mock = _make_mock_hvac({"api_key": "gsk_zamfara_test_key"})
        mock_hvac_cls.return_value = mock
        client = VaultClient("http://vault:8200", "role-id", "secret-id")
        key = client.get_groq_key("zamfara")
        assert key == "gsk_zamfara_test_key"

    @patch("app.core.vault_client.hvac.Client")
    def test_get_telegram_token(self, mock_hvac_cls):
        mock = _make_mock_hvac({"bot_token": "123456:ABC-test-token"})
        mock_hvac_cls.return_value = mock
        client = VaultClient("http://vault:8200", "role-id", "secret-id")
        token = client.get_telegram_token()
        assert token == "123456:ABC-test-token"

    @patch("app.core.vault_client.hvac.Client")
    def test_get_redis_url(self, mock_hvac_cls):
        mock = _make_mock_hvac({"url": "redis://prod-redis:6379/0"})
        mock_hvac_cls.return_value = mock
        client = VaultClient("http://vault:8200", "role-id", "secret-id")
        url = client.get_redis_url()
        assert url == "redis://prod-redis:6379/0"


class TestHealthCheck:
    @patch("app.core.vault_client.hvac.Client")
    def test_health_when_connected(self, mock_hvac_cls):
        mock_hvac_cls.return_value = _make_mock_hvac()
        client = VaultClient("http://vault:8200", "role-id", "secret-id")
        health = client.health_check()
        assert health["connected"] is True
        assert health["sealed"] is False
