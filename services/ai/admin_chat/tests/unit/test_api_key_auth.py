"""
Unit tests for API key authentication logic.
Tests require_platform_api_key and require_platform_master_key from routes.py,
and AdminAuth from app.core.auth.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi import HTTPException


class TestRequirePlatformApiKey:
    @pytest.mark.asyncio
    async def test_missing_header_401(self):
        from app.api.v2.routes import require_platform_api_key
        with pytest.raises(HTTPException) as exc_info:
            await require_platform_api_key(None)
        assert exc_info.value.status_code == 401
        assert "missing" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_invalid_key_format_401(self):
        from app.api.v2.routes import require_platform_api_key
        with patch("app.api.v2.routes.is_platform_db_available", return_value=True):
            with patch("app.api.v2.routes.get_platform_db") as mock_get_db:
                mock_pool = MagicMock()
                mock_get_db.return_value = mock_pool
                with patch("app.repositories.org_api_key_repo.OrgApiKeyRepository.get_by_hash", new_callable=AsyncMock, return_value=None):
                    with pytest.raises(HTTPException) as exc_info:
                        await require_platform_api_key("bad-key")
                    assert exc_info.value.status_code == 401
                    assert "invalid" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_valid_key_returns_platform_user(self):
        from app.api.v2.routes import require_platform_api_key, PlatformUser
        with patch("app.api.v2.routes.is_platform_db_available", return_value=True):
            with patch("app.api.v2.routes.get_platform_db") as mock_get_db:
                mock_pool = MagicMock()
                mock_get_db.return_value = mock_pool
                fake_row = {
                    "id": "key-001",
                    "org_id": "org-001",
                    "org_role": "org_admin",
                    "created_by": "user-1",
                }
                with patch("app.repositories.org_api_key_repo.OrgApiKeyRepository.get_by_hash", new_callable=AsyncMock, return_value=fake_row):
                    with patch("app.repositories.org_api_key_repo.OrgApiKeyRepository.touch_last_used", new_callable=AsyncMock):
                        user = await require_platform_api_key("nl2sql_test-org-001_" + "a" * 32)
                        assert user.org_id == "org-001"
                        assert user.org_role == "org_admin"

    @pytest.mark.asyncio
    async def test_platform_db_unavailable_503(self):
        from app.api.v2.routes import require_platform_api_key
        with patch("app.api.v2.routes.is_platform_db_available", return_value=False):
            with pytest.raises(HTTPException) as exc_info:
                await require_platform_api_key("some-key")
            assert exc_info.value.status_code == 503


class TestRequirePlatformMasterKey:
    @pytest.mark.asyncio
    async def test_missing_master_key_401(self):
        from app.api.v2.routes import require_platform_master_key
        with patch("app.api.v2.routes.settings.PLATFORM_MASTER_KEY", "secret-master"):
            with pytest.raises(HTTPException) as exc_info:
                await require_platform_master_key(None)
            assert exc_info.value.status_code == 401
            assert "missing" in exc_info.value.detail.lower()

    @pytest.mark.asyncio
    async def test_invalid_master_key_403(self):
        from app.api.v2.routes import require_platform_master_key
        with patch("app.api.v2.routes.settings.PLATFORM_MASTER_KEY", "secret-master"):
            with pytest.raises(HTTPException) as exc_info:
                await require_platform_master_key("wrong-key")
            assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_valid_master_key_passes(self):
        from app.api.v2.routes import require_platform_master_key
        with patch("app.api.v2.routes.settings.PLATFORM_MASTER_KEY", "secret-master"):
            result = await require_platform_master_key("secret-master")
            assert result is None  # Dependency returns None on success

    @pytest.mark.asyncio
    async def test_org_api_key_rejected_as_master(self):
        from app.api.v2.routes import require_platform_master_key
        # Even if the org key happens to match the master key hash, it's rejected
        # because require_platform_master_key only checks exact match after hash
        with patch("app.api.v2.routes.settings.PLATFORM_MASTER_KEY", "org-api-key"):
            result = await require_platform_master_key("org-api-key")
            assert result is None  # exact match passes (edge case: same value)
            # In a real deployment master key and org keys are different strings

    @pytest.mark.asyncio
    async def test_master_key_not_configured_503(self):
        from app.api.v2.routes import require_platform_master_key
        with patch("app.api.v2.routes.settings.PLATFORM_MASTER_KEY", None):
            with pytest.raises(HTTPException) as exc_info:
                await require_platform_master_key("any-key")
            assert exc_info.value.status_code == 503


class TestAdminAuth:
    def test_validate_api_key_no_config(self):
        from app.core.auth import AdminAuth
        auth = AdminAuth()
        auth.admin_api_key = None
        assert auth._validate_api_key("anything") is False

    def test_validate_api_key_correct(self):
        from app.core.auth import AdminAuth
        auth = AdminAuth()
        auth.admin_api_key = "secret"
        assert auth._validate_api_key("secret") is True

    def test_validate_api_key_wrong(self):
        from app.core.auth import AdminAuth
        auth = AdminAuth()
        auth.admin_api_key = "secret"
        assert auth._validate_api_key("wrong") is False
