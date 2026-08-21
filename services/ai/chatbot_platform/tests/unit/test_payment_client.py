"""Unit tests for app/services/payment_client.py — the real payment-initiation flow.

Mocks httpx.AsyncClient entirely; no real Paystack/Stripe calls. Confirms: (1) only published
HIU_PACKS tiers are sellable — an arbitrary or negotiated-tier amount is rejected before any
network call, (2) org_id/hiu_amount metadata is set correctly for the webhook handlers to read
back, (3) each provider's request is shaped the way that provider's API actually expects
(Paystack: JSON, amount in cents; Stripe: form-encoded, bracket-style nested keys).
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.payment_client import InvalidHiuPack, initiate_paystack_topup, initiate_stripe_topup


def _mock_response(json_body, status_code=200):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_body
    resp.raise_for_status = MagicMock()
    return resp


class TestInitiatePaystackTopup:
    @pytest.mark.asyncio
    async def test_rejects_a_pack_size_not_in_hiu_packs(self):
        with pytest.raises(InvalidHiuPack):
            await initiate_paystack_topup(org_id="org-1", email="a@b.com", pack_hius=999999)

    @pytest.mark.asyncio
    async def test_rejects_the_negotiated_enterprise_tier(self):
        """HIU_PACKS' 50000 tier has price_usd=None — must not be sellable via self-serve topup."""
        with pytest.raises(InvalidHiuPack):
            await initiate_paystack_topup(org_id="org-1", email="a@b.com", pack_hius=50000)

    @pytest.mark.asyncio
    async def test_sends_org_id_and_hiu_amount_as_metadata_and_amount_in_cents(self):
        mock_client = AsyncMock()
        mock_client.__aenter__.return_value = mock_client
        mock_client.post.return_value = _mock_response(
            {"status": True, "message": "ok", "data": {"authorization_url": "https://paystack.test/pay/abc"}}
        )
        with patch("httpx.AsyncClient", return_value=mock_client):
            url = await initiate_paystack_topup(org_id="org-42", email="admin@org42.com", pack_hius=1000)

        assert url == "https://paystack.test/pay/abc"
        _, kwargs = mock_client.post.call_args
        assert kwargs["json"]["amount"] == 7000  # HIU_PACKS: 1000 hius -> $70 -> 7000 cents
        assert kwargs["json"]["metadata"] == {"org_id": "org-42", "hiu_amount": 1000}
        assert kwargs["json"]["email"] == "admin@org42.com"
        assert kwargs["headers"]["Authorization"].startswith("Bearer ")

    @pytest.mark.asyncio
    async def test_raises_when_paystack_reports_failure_status(self):
        mock_client = AsyncMock()
        mock_client.__aenter__.return_value = mock_client
        mock_client.post.return_value = _mock_response({"status": False, "message": "invalid email"})
        with patch("httpx.AsyncClient", return_value=mock_client):
            with pytest.raises(RuntimeError, match="invalid email"):
                await initiate_paystack_topup(org_id="org-1", email="bad", pack_hius=100)


class TestInitiateStripeTopup:
    @pytest.mark.asyncio
    async def test_rejects_a_pack_size_not_in_hiu_packs(self):
        with pytest.raises(InvalidHiuPack):
            await initiate_stripe_topup(org_id="org-1", pack_hius=42)

    @pytest.mark.asyncio
    async def test_sends_form_encoded_line_items_and_metadata(self):
        mock_client = AsyncMock()
        mock_client.__aenter__.return_value = mock_client
        mock_client.post.return_value = _mock_response({"id": "cs_test_1", "url": "https://checkout.stripe.test/cs_test_1"})
        with patch("httpx.AsyncClient", return_value=mock_client):
            url = await initiate_stripe_topup(org_id="org-42", pack_hius=500)

        assert url == "https://checkout.stripe.test/cs_test_1"
        _, kwargs = mock_client.post.call_args
        form = kwargs["data"]
        assert form["mode"] == "payment"
        assert form["line_items[0][price_data][unit_amount]"] == "4000"  # 500 hius -> $40 -> 4000 cents
        assert form["line_items[0][price_data][currency]"] == "usd"
        assert form["metadata[org_id]"] == "org-42"
        assert form["metadata[hiu_amount]"] == "500"
        assert kwargs["headers"]["Authorization"].startswith("Bearer ")
