"""Unit tests for HIU metering wired into admin_chat's auth dependencies
(require_org_member_scoped/require_org_admin_scoped in agency/auth.py, and
require_platform_api_key in v2/routes.py).

HiuClient.debit is patched directly (at its defining class, shared.hiu.client.HiuClient) rather
than at each call site's lazy `from shared.hiu import ...`, since patching the class method
itself is import-path-independent.
"""

import pytest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from shared.hiu import HiuInsufficientBalance


class TestOrgAuthHiuMetering:
    def _org_user(self, *, scope=None, org_role="org_viewer"):
        from app.api.v1.agency.auth import OrgUser
        return OrgUser(user_id="u1", org_id="org-1", org_role=org_role, scope=scope)

    @pytest.mark.asyncio
    async def test_insufficient_balance_blocks_the_call(self):
        from app.api.v1.agency.auth import require_org_member_scoped

        dependency = require_org_member_scoped("dhis2")
        user = self._org_user(scope=["dhis2"])

        with patch(
            "shared.hiu.client.HiuClient.debit",
            new_callable=AsyncMock,
            side_effect=HiuInsufficientBalance("org-1", "dhis2", 0),
        ):
            with pytest.raises(HTTPException) as exc:
                await dependency(user=user)
        assert exc.value.status_code == 402

    @pytest.mark.asyncio
    async def test_sufficient_balance_passes_through(self):
        from app.api.v1.agency.auth import require_org_member_scoped

        dependency = require_org_member_scoped("dhis2")
        user = self._org_user(scope=["dhis2"])

        with patch("shared.hiu.client.HiuClient.debit", new_callable=AsyncMock, return_value=98):
            result = await dependency(user=user)
        assert result is user

    @pytest.mark.asyncio
    async def test_ledger_unreachable_fails_open(self):
        """HiuClient.debit itself already swallows network errors and returns None (see its own
        docstring) — this confirms the auth dependency built on top of it doesn't add a second
        layer that turns that into a hard failure."""
        from app.api.v1.agency.auth import require_org_member_scoped

        dependency = require_org_member_scoped("dhis2")
        user = self._org_user(scope=["dhis2"])

        with patch("shared.hiu.client.HiuClient.debit", new_callable=AsyncMock, return_value=None):
            result = await dependency(user=user)
        assert result is user


class TestPlatformApiKeyHiuMetering:
    @pytest.mark.asyncio
    async def test_insufficient_balance_is_402(self):
        from app.api.v2.routes import require_platform_api_key

        fake_row = {
            "id": "key-1", "org_id": "org-1", "org_role": "org_admin",
            "created_by": "user-1", "scope": None,
        }
        with patch("app.api.v2.routes.is_platform_db_available", return_value=True):
            with patch("app.api.v2.routes.get_platform_db"):
                with patch(
                    "app.repositories.org_api_key_repo.OrgApiKeyRepository.get_by_hash",
                    new_callable=AsyncMock, return_value=fake_row,
                ):
                    with patch(
                        "shared.hiu.client.HiuClient.debit",
                        new_callable=AsyncMock,
                        side_effect=HiuInsufficientBalance("org-1", "hivalink", 0),
                    ):
                        with pytest.raises(HTTPException) as exc:
                            await require_platform_api_key("raw-key")
        assert exc.value.status_code == 402

    @pytest.mark.asyncio
    async def test_ledger_unreachable_fails_open(self):
        from app.api.v2.routes import require_platform_api_key

        fake_row = {
            "id": "key-1", "org_id": "org-1", "org_role": "org_admin",
            "created_by": "user-1", "scope": None,
        }
        with patch("app.api.v2.routes.is_platform_db_available", return_value=True):
            with patch("app.api.v2.routes.get_platform_db"):
                with patch(
                    "app.repositories.org_api_key_repo.OrgApiKeyRepository.get_by_hash",
                    new_callable=AsyncMock, return_value=fake_row,
                ):
                    with patch(
                        "app.repositories.org_api_key_repo.OrgApiKeyRepository.touch_last_used",
                        new_callable=AsyncMock,
                    ):
                        with patch(
                            "shared.hiu.client.HiuClient.debit",
                            new_callable=AsyncMock, return_value=None,
                        ):
                            user = await require_platform_api_key("raw-key")
        assert user.org_id == "org-1"
