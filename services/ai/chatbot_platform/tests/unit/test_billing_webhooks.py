"""Unit tests for the Paystack/Stripe webhook handlers in app/api/v1/billing.py.

Goes through the real HTTP layer (httpx AsyncClient + ASGITransport against the real app, same
pattern as tests/vetting/test_list_claims_route.py) since signature verification needs a real
raw request body — not something easily faked by calling the route function directly. get_db is
overridden with a dummy (never actually queried; hiu_ledger.credit is mocked entirely) rather
than going through conftest.py's real SQLite fixture, to avoid this repo's pre-existing SQLite
test-DB flakiness documented in test_list_claims_route.py.
"""

import hashlib
import hmac
import json

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from unittest.mock import AsyncMock, patch

from app.core.database import get_db
from app.middleware.rate_limiter import _bucket as _global_rate_bucket
from main import app

PAYSTACK_SECRET = "sk_test_paystack_secret"
STRIPE_SECRET = "whsec_test_stripe_secret"


@pytest_asyncio.fixture
async def client():
    async def _fake_get_db():
        yield object()  # never touched — hiu_ledger.credit is mocked in every test below

    app.dependency_overrides[get_db] = _fake_get_db

    # The app's RateLimitMiddleware uses a module-level, process-lifetime TokenBucket keyed by
    # client host (no X-API-Key on these webhook calls, so every httpx test client in this
    # process — including other test files' — shares one bucket). Reset it around each test so
    # this file's repeated real HTTP calls can't exhaust it out from under unrelated tests run
    # in the same pytest session (this bit tests/vetting/test_list_claims_route.py before this
    # fix, purely from running in the same process — not a pre-existing issue in that file).
    _global_rate_bucket._buckets.clear()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()
    _global_rate_bucket._buckets.clear()


def _paystack_body(*, org_id="org-1", hiu_amount=100, reference="ref-1"):
    return {
        "event": "charge.success",
        "data": {"reference": reference, "metadata": {"org_id": org_id, "hiu_amount": hiu_amount}},
    }


def _paystack_signature(raw_body: bytes, secret: str) -> str:
    return hmac.new(secret.encode(), raw_body, hashlib.sha512).hexdigest()


class TestPaystackWebhook:
    @pytest.mark.asyncio
    async def test_missing_signature_is_401(self, client):
        with patch("app.core.config.settings.PAYSTACK_SECRET_KEY", PAYSTACK_SECRET):
            response = await client.post("/api/v1/billing/webhooks/paystack", json=_paystack_body())
        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_wrong_signature_is_401(self, client):
        with patch("app.core.config.settings.PAYSTACK_SECRET_KEY", PAYSTACK_SECRET):
            response = await client.post(
                "/api/v1/billing/webhooks/paystack",
                json=_paystack_body(),
                headers={"x-paystack-signature": "not-the-real-signature"},
            )
        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_secret_not_configured_is_503(self, client):
        with patch("app.core.config.settings.PAYSTACK_SECRET_KEY", None):
            response = await client.post("/api/v1/billing/webhooks/paystack", json=_paystack_body())
        assert response.status_code == 503

    @pytest.mark.asyncio
    async def test_valid_signature_credits_the_ledger(self, client):
        raw = json.dumps(_paystack_body(org_id="org-42", hiu_amount=250, reference="ref-42")).encode()
        sig = _paystack_signature(raw, PAYSTACK_SECRET)
        with patch("app.core.config.settings.PAYSTACK_SECRET_KEY", PAYSTACK_SECRET):
            with patch("app.services.hiu_ledger.credit", new_callable=AsyncMock, return_value=350) as mock_credit:
                response = await client.post(
                    "/api/v1/billing/webhooks/paystack",
                    content=raw,
                    headers={"content-type": "application/json", "x-paystack-signature": sig},
                )
        assert response.status_code == 200
        mock_credit.assert_awaited_once()
        _, kwargs = mock_credit.call_args
        assert kwargs["reason"] == "paystack_topup"
        assert kwargs["reference"] == "ref-42"

    @pytest.mark.asyncio
    async def test_missing_metadata_does_not_credit_but_still_returns_200(self, client):
        body = {"event": "charge.success", "data": {"reference": "ref-no-meta", "metadata": {}}}
        raw = json.dumps(body).encode()
        sig = _paystack_signature(raw, PAYSTACK_SECRET)
        with patch("app.core.config.settings.PAYSTACK_SECRET_KEY", PAYSTACK_SECRET):
            with patch("app.services.hiu_ledger.credit", new_callable=AsyncMock) as mock_credit:
                response = await client.post(
                    "/api/v1/billing/webhooks/paystack",
                    content=raw,
                    headers={"content-type": "application/json", "x-paystack-signature": sig},
                )
        assert response.status_code == 200
        mock_credit.assert_not_awaited()


def _stripe_signature_header(raw_body: bytes, secret: str, timestamp: str = "1700000000") -> str:
    signed_payload = f"{timestamp}.".encode() + raw_body
    v1 = hmac.new(secret.encode(), signed_payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={v1}"


class TestStripeWebhook:
    @pytest.mark.asyncio
    async def test_missing_signature_is_401(self, client):
        with patch("app.core.config.settings.STRIPE_WEBHOOK_SECRET", STRIPE_SECRET):
            response = await client.post("/api/v1/billing/webhooks/stripe", json={"type": "checkout.session.completed"})
        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_wrong_signature_is_401(self, client):
        with patch("app.core.config.settings.STRIPE_WEBHOOK_SECRET", STRIPE_SECRET):
            response = await client.post(
                "/api/v1/billing/webhooks/stripe",
                json={"type": "checkout.session.completed"},
                headers={"Stripe-Signature": "t=123,v1=deadbeef"},
            )
        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_valid_signature_credits_the_ledger(self, client):
        body = {
            "type": "checkout.session.completed",
            "data": {"object": {"id": "cs_test_1", "metadata": {"org_id": "org-7", "hiu_amount": "80"}}},
        }
        raw = json.dumps(body).encode()
        sig_header = _stripe_signature_header(raw, STRIPE_SECRET)
        with patch("app.core.config.settings.STRIPE_WEBHOOK_SECRET", STRIPE_SECRET):
            with patch("app.services.hiu_ledger.credit", new_callable=AsyncMock, return_value=80) as mock_credit:
                response = await client.post(
                    "/api/v1/billing/webhooks/stripe",
                    content=raw,
                    headers={"content-type": "application/json", "Stripe-Signature": sig_header},
                )
        assert response.status_code == 200
        mock_credit.assert_awaited_once()
        _, kwargs = mock_credit.call_args
        assert kwargs["reason"] == "stripe_topup"
        assert kwargs["reference"] == "cs_test_1"
