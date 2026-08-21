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

    @pytest.mark.asyncio
    async def test_hiu_category_and_action_are_passed_through_to_the_client(self):
        """A route wired with hiu_category/hiu_action (e.g. portal/dhis2.py's several distinct
        dependency instances) must have that specific action reach HiuClient.debit, not just
        the coarse scope — otherwise every route in a multi-action router would silently bill
        at the same flat rate regardless of which real action it performs."""
        from app.api.v1.agency.auth import require_org_member_scoped

        dependency = require_org_member_scoped(
            "dhis2", hiu_category="data_quality_intelligence", hiu_action="outlier_detection",
        )
        user = self._org_user(scope=["dhis2"])

        with patch("shared.hiu.client.HiuClient.debit", new_callable=AsyncMock, return_value=92) as mock_debit:
            await dependency(user=user)
        _, kwargs = mock_debit.call_args
        assert kwargs["category"] == "data_quality_intelligence"
        assert kwargs["action"] == "outlier_detection"

    @pytest.mark.asyncio
    async def test_meter_false_skips_the_automatic_debit(self):
        """agency/insights.py's dependency uses meter=False because its real cost depends on
        body.insight_type, known only after the request is parsed — the dependency itself must
        not debit anything, leaving that to the handler's own explicit debit_hiu_action call."""
        from app.api.v1.agency.auth import require_org_member_scoped

        dependency = require_org_member_scoped("hivalink", meter=False)
        user = self._org_user(scope=["hivalink"])

        with patch("shared.hiu.client.HiuClient.debit", new_callable=AsyncMock) as mock_debit:
            result = await dependency(user=user)
        mock_debit.assert_not_awaited()
        assert result is user

    @pytest.mark.asyncio
    async def test_debit_hiu_action_used_directly_by_a_route_handler(self):
        """The explicit path agency/insights.py calls once it knows the real insight_type."""
        from app.api.v1.agency.auth import debit_hiu_action

        user = self._org_user(scope=["hivalink"])
        with patch("shared.hiu.client.HiuClient.debit", new_callable=AsyncMock, return_value=95) as mock_debit:
            await debit_hiu_action(user, "hivalink", category="analytics_intelligence", action="trend_analysis")
        _, kwargs = mock_debit.call_args
        assert kwargs["category"] == "analytics_intelligence"
        assert kwargs["action"] == "trend_analysis"


class TestRequireOrgMemberAnyScope:
    """portal/export.py's dependency — genuinely shared across hivalink and dhis2 callers."""

    def _org_user(self, *, scope=None):
        from app.api.v1.agency.auth import OrgUser
        return OrgUser(user_id="u1", org_id="org-1", org_role="org_viewer", scope=scope)

    @pytest.mark.asyncio
    async def test_unrestricted_key_passes(self):
        from app.api.v1.agency.auth import require_org_member_any_scope

        dependency = require_org_member_any_scope(
            ["hivalink", "dhis2"], hiu_category="enterprise_intelligence", hiu_action="generate_professional_report",
        )
        user = self._org_user(scope=None)
        with patch("shared.hiu.client.HiuClient.debit", new_callable=AsyncMock, return_value=90):
            result = await dependency(user=user)
        assert result is user

    @pytest.mark.asyncio
    async def test_key_scoped_to_either_surface_passes(self):
        from app.api.v1.agency.auth import require_org_member_any_scope

        dependency = require_org_member_any_scope(
            ["hivalink", "dhis2"], hiu_category="enterprise_intelligence", hiu_action="generate_professional_report",
        )
        with patch("shared.hiu.client.HiuClient.debit", new_callable=AsyncMock, return_value=90):
            result_hivalink = await dependency(user=self._org_user(scope=["hivalink"]))
            result_dhis2 = await dependency(user=self._org_user(scope=["dhis2"]))
        assert result_hivalink.scope == ["hivalink"]
        assert result_dhis2.scope == ["dhis2"]

    @pytest.mark.asyncio
    async def test_key_scoped_to_neither_surface_is_rejected(self):
        from app.api.v1.agency.auth import require_org_member_any_scope

        dependency = require_org_member_any_scope(
            ["hivalink", "dhis2"], hiu_category="enterprise_intelligence", hiu_action="generate_professional_report",
        )
        user = self._org_user(scope=["some-other-product"])
        with pytest.raises(HTTPException) as exc:
            await dependency(user=user)
        assert exc.value.status_code == 403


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
