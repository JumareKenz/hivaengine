"""Unit tests for POST /billing/topup and GET /billing/topup/packs (app/api/v1/billing.py).

Goes through the real HTTP layer (same ASGITransport pattern as test_billing_webhooks.py),
with get_current_org overridden to a fake org and payment_client's initiate_* functions
mocked — this file is about the route's own auth/validation/dispatch logic, not
payment_client's request-shaping (covered in test_payment_client.py).
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.security import get_current_org
from app.middleware.rate_limiter import _bucket as _global_rate_bucket
from app.services.payment_client import InvalidHiuPack
from main import app

FAKE_ORG = SimpleNamespace(id="org-42", contact_email="admin@org42.com")


@pytest_asyncio.fixture
async def client():
    app.dependency_overrides[get_current_org] = lambda: FAKE_ORG
    _global_rate_bucket._buckets.clear()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()
    _global_rate_bucket._buckets.clear()


class TestListTopupPacks:
    @pytest.mark.asyncio
    async def test_returns_only_self_serve_priced_packs(self, client):
        resp = await client.get("/api/v1/billing/topup/packs")
        assert resp.status_code == 200
        packs = resp.json()
        assert all(p["price_usd"] is not None for p in packs)
        assert not any(p["hius"] == 50000 for p in packs)  # negotiated enterprise tier excluded


class TestGetHiuBalance:
    @pytest.mark.asyncio
    async def test_returns_the_orgs_current_balance(self, client):
        with patch("app.api.v1.billing.hiu_ledger.get_balance", new_callable=AsyncMock, return_value=42):
            resp = await client.get("/api/v1/billing/hiu-balance")
        assert resp.status_code == 200
        assert resp.json() == {"balance": 42}

    @pytest.mark.asyncio
    async def test_queries_the_ledger_for_the_authenticated_org(self, client):
        with patch(
            "app.api.v1.billing.hiu_ledger.get_balance", new_callable=AsyncMock, return_value=0,
        ) as mock_get_balance:
            await client.get("/api/v1/billing/hiu-balance")
        _, org_id_arg = mock_get_balance.call_args[0]
        assert org_id_arg == "org-42"


class TestInitiateTopup:
    @pytest.mark.asyncio
    async def test_paystack_missing_secret_is_503(self, client):
        with patch("app.api.v1.billing.settings") as mock_settings:
            mock_settings.PAYSTACK_SECRET_KEY = None
            resp = await client.post("/api/v1/billing/topup", json={"pack_hius": 100, "provider": "paystack"})
        assert resp.status_code == 503

    @pytest.mark.asyncio
    async def test_stripe_missing_secret_is_503(self, client):
        with patch("app.api.v1.billing.settings") as mock_settings:
            mock_settings.STRIPE_SECRET_KEY = None
            resp = await client.post("/api/v1/billing/topup", json={"pack_hius": 100, "provider": "stripe"})
        assert resp.status_code == 503

    @pytest.mark.asyncio
    async def test_paystack_success_returns_checkout_url(self, client):
        with patch("app.api.v1.billing.settings") as mock_settings:
            mock_settings.PAYSTACK_SECRET_KEY = "sk_test"
            with patch(
                "app.services.payment_client.initiate_paystack_topup",
                new_callable=AsyncMock, return_value="https://paystack.test/pay/abc",
            ) as mock_init:
                resp = await client.post("/api/v1/billing/topup", json={"pack_hius": 100, "provider": "paystack"})
        assert resp.status_code == 200
        assert resp.json()["checkout_url"] == "https://paystack.test/pay/abc"
        _, kwargs = mock_init.call_args
        assert kwargs["org_id"] == "org-42"
        assert kwargs["email"] == "admin@org42.com"
        assert kwargs["pack_hius"] == 100

    @pytest.mark.asyncio
    async def test_stripe_success_returns_checkout_url(self, client):
        with patch("app.api.v1.billing.settings") as mock_settings:
            mock_settings.STRIPE_SECRET_KEY = "sk_test"
            with patch(
                "app.services.payment_client.initiate_stripe_topup",
                new_callable=AsyncMock, return_value="https://checkout.stripe.test/cs_1",
            ):
                resp = await client.post("/api/v1/billing/topup", json={"pack_hius": 100, "provider": "stripe"})
        assert resp.status_code == 200
        assert resp.json()["checkout_url"] == "https://checkout.stripe.test/cs_1"

    @pytest.mark.asyncio
    async def test_invalid_pack_size_is_422(self, client):
        with patch("app.api.v1.billing.settings") as mock_settings:
            mock_settings.PAYSTACK_SECRET_KEY = "sk_test"
            with patch(
                "app.services.payment_client.initiate_paystack_topup",
                new_callable=AsyncMock, side_effect=InvalidHiuPack(999),
            ):
                resp = await client.post("/api/v1/billing/topup", json={"pack_hius": 999, "provider": "paystack"})
        assert resp.status_code == 422
