"""
Unit tests for per-product API key scoping in admin_chat.

Covers:
  - app.api.v2.routes.require_platform_api_key's new scope check ("hivalink" surface)
  - app.api.v1.agency.auth._check_scope / require_org_member_scoped / require_org_admin_scoped
  - app.repositories.org_api_key_repo's API_KEY_SCOPES validation in create()

Follows the existing tests/unit/test_api_key_auth.py pattern (direct calls + patch/AsyncMock),
not a full HTTP/DB fixture.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException


class TestRequirePlatformApiKeyScope:
    @pytest.mark.asyncio
    async def test_unscoped_key_passes_hivalink_check(self):
        from app.api.v2.routes import require_platform_api_key
        with patch("app.api.v2.routes.is_platform_db_available", return_value=True):
            with patch("app.api.v2.routes.get_platform_db") as mock_get_db:
                mock_get_db.return_value = MagicMock()
                fake_row = {
                    "id": "key-001", "org_id": "org-001", "org_role": "org_admin",
                    "created_by": "user-1", "scope": None,
                }
                with patch("app.repositories.org_api_key_repo.OrgApiKeyRepository.get_by_hash", new_callable=AsyncMock, return_value=fake_row):
                    with patch("app.repositories.org_api_key_repo.OrgApiKeyRepository.touch_last_used", new_callable=AsyncMock):
                        user = await require_platform_api_key("raw-key")
                        assert user.org_id == "org-001"
                        assert user.scope is None

    @pytest.mark.asyncio
    async def test_hivalink_scoped_key_passes(self):
        from app.api.v2.routes import require_platform_api_key
        with patch("app.api.v2.routes.is_platform_db_available", return_value=True):
            with patch("app.api.v2.routes.get_platform_db") as mock_get_db:
                mock_get_db.return_value = MagicMock()
                fake_row = {
                    "id": "key-002", "org_id": "org-001", "org_role": "org_admin",
                    "created_by": "user-1", "scope": ["hivalink"],
                }
                with patch("app.repositories.org_api_key_repo.OrgApiKeyRepository.get_by_hash", new_callable=AsyncMock, return_value=fake_row):
                    with patch("app.repositories.org_api_key_repo.OrgApiKeyRepository.touch_last_used", new_callable=AsyncMock):
                        user = await require_platform_api_key("raw-key")
                        assert user.scope == ["hivalink"]

    @pytest.mark.asyncio
    async def test_dhis2_only_key_rejected_on_platform_route(self):
        """A key scoped only to 'dhis2' must not reach /api/v2/platform/* (the HivaLink surface)."""
        from app.api.v2.routes import require_platform_api_key
        with patch("app.api.v2.routes.is_platform_db_available", return_value=True):
            with patch("app.api.v2.routes.get_platform_db") as mock_get_db:
                mock_get_db.return_value = MagicMock()
                fake_row = {
                    "id": "key-003", "org_id": "org-001", "org_role": "org_admin",
                    "created_by": "user-1", "scope": ["dhis2"],
                }
                with patch("app.repositories.org_api_key_repo.OrgApiKeyRepository.get_by_hash", new_callable=AsyncMock, return_value=fake_row):
                    with pytest.raises(HTTPException) as exc_info:
                        await require_platform_api_key("raw-key")
                    assert exc_info.value.status_code == 403
                    assert "hivalink" in exc_info.value.detail


class TestOrgAuthScopeChecking:
    def _org_user(self, *, scope=None, org_role="org_viewer"):
        from app.api.v1.agency.auth import OrgUser
        return OrgUser(user_id="u1", org_id="org-1", org_role=org_role, scope=scope)

    def test_unscoped_user_passes_any_surface(self):
        from app.api.v1.agency.auth import _check_scope
        user = self._org_user(scope=None)
        assert _check_scope(user, "dhis2") is user
        assert _check_scope(user, "hivalink") is user

    def test_scoped_user_rejects_a_surface_it_does_not_list(self):
        from app.api.v1.agency.auth import _check_scope
        user = self._org_user(scope=["hivalink"])
        with pytest.raises(HTTPException) as exc_info:
            _check_scope(user, "dhis2")
        assert exc_info.value.status_code == 403
        assert "dhis2" in exc_info.value.detail

    def test_scoped_user_accepts_a_surface_it_lists(self):
        from app.api.v1.agency.auth import _check_scope
        user = self._org_user(scope=["hivalink", "dhis2"])
        assert _check_scope(user, "dhis2") is user

    @pytest.mark.asyncio
    async def test_require_org_member_scoped_rejects_wrong_surface(self):
        """require_org_member_scoped(surface) returns an async dependency whose `user` parameter
        defaults to Depends(require_org_member) — FastAPI resolves that default only when the
        app calls it, so calling the function directly with an explicit user= kwarg bypasses
        that and exercises just this function's own scope-checking logic."""
        from app.api.v1.agency.auth import require_org_member_scoped

        dependency = require_org_member_scoped("dhis2")
        wrong_scope_user = self._org_user(scope=["hivalink"], org_role="org_viewer")

        with pytest.raises(HTTPException) as exc_info:
            await dependency(user=wrong_scope_user)
        assert exc_info.value.status_code == 403
        assert "dhis2" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_require_org_member_scoped_accepts_matching_surface(self):
        from app.api.v1.agency.auth import require_org_member_scoped

        dependency = require_org_member_scoped("dhis2")
        matching_user = self._org_user(scope=["dhis2"], org_role="org_viewer")

        result = await dependency(user=matching_user)
        assert result is matching_user

    @pytest.mark.asyncio
    async def test_require_org_admin_scoped_enforces_role_and_scope(self):
        """require_org_admin_scoped(surface) similarly defaults `user` to
        Depends(require_org_admin) — the role check has already run by the time this function's
        own body executes, so passing an org_viewer directly here tests only the scope layer;
        _check_role's own role enforcement is covered separately below."""
        from app.api.v1.agency.auth import require_org_admin_scoped, _check_role

        dependency = require_org_admin_scoped("dhis2")
        admin_user = self._org_user(scope=["dhis2"], org_role="org_admin")
        wrong_scope_admin = self._org_user(scope=["hivalink"], org_role="org_admin")

        result = await dependency(user=admin_user)
        assert result is admin_user

        with pytest.raises(HTTPException) as exc_info:
            await dependency(user=wrong_scope_admin)
        assert exc_info.value.status_code == 403

        # Role enforcement itself (independent of scope) is _check_role's job:
        viewer_user = self._org_user(scope=None, org_role="org_viewer")
        with pytest.raises(HTTPException) as exc_info:
            _check_role(viewer_user, "org_admin")
        assert exc_info.value.status_code == 403


class TestOrgApiKeyRepositoryScopeValidation:
    @pytest.mark.asyncio
    async def test_create_rejects_unknown_scope(self):
        from app.repositories.org_api_key_repo import OrgApiKeyRepository

        repo = OrgApiKeyRepository(pool=MagicMock())
        with pytest.raises(ValueError):
            await repo.create(
                org_id="org-1", name="test", key_hash="h", key_prefix="p",
                scope=["not-a-real-surface"],
            )

    @pytest.mark.asyncio
    async def test_create_accepts_known_scopes(self):
        from app.repositories.org_api_key_repo import OrgApiKeyRepository

        mock_pool = MagicMock()
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value={"id": "k1", "scope": ["hivalink", "dhis2"]})
        mock_pool.acquire.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
        mock_pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)

        repo = OrgApiKeyRepository(pool=mock_pool)
        row = await repo.create(
            org_id="org-1", name="test", key_hash="h", key_prefix="p",
            scope=["hivalink", "dhis2"],
        )
        assert row["scope"] == ["hivalink", "dhis2"]

    @pytest.mark.asyncio
    async def test_create_accepts_none_scope_as_unrestricted(self):
        from app.repositories.org_api_key_repo import OrgApiKeyRepository

        mock_pool = MagicMock()
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value={"id": "k1", "scope": None})
        mock_pool.acquire.return_value.__aenter__ = AsyncMock(return_value=mock_conn)
        mock_pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)

        repo = OrgApiKeyRepository(pool=mock_pool)
        row = await repo.create(org_id="org-1", name="test", key_hash="h", key_prefix="p")
        assert row["scope"] is None
