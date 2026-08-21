"""HIU top-up payment initiation — the piece billing.py's webhook docstrings flagged as
missing since the Paystack/Stripe signature-verification work: those webhooks credit the
ledger on `metadata.org_id`/`metadata.hiu_amount`, but nothing set that metadata because no
initiation flow existed. This module is that flow's server-to-server half: it calls Paystack's
Initialize Transaction / Stripe's Checkout Sessions API to get a hosted, PCI-scope-free payment
page, embedding the org_id/hiu_amount as metadata so the existing webhook handlers can credit
the right org the right amount once payment completes. Neither provider's checkout page is
built by this codebase — that's the whole point of using their hosted checkout instead of
collecting card details ourselves.

Only sells packs listed in shared/hiu/costs.py's HIU_PACKS (a fixed, published price list) —
never an arbitrary caller-supplied amount — because both providers derive the charged amount
directly from what we send them; accepting an arbitrary `hiu_amount`/price pair from the
caller would let a caller set their own price for HIU. The "enterprise" 50000 tier
(price_usd=None) is excluded — that one is negotiated, not self-serve.
"""

import logging
import uuid

import httpx

from app.core.config import settings

logger = logging.getLogger("hiva.payment_client")


class InvalidHiuPack(Exception):
    def __init__(self, pack_hius: int):
        self.pack_hius = pack_hius
        super().__init__(f"{pack_hius} is not a valid self-serve HIU pack size")


def _pack_price_usd(pack_hius: int) -> float:
    from shared.hiu import HIU_PACKS  # lazy: shared may be unmounted locally, see other lazy imports in this codebase

    for pack in HIU_PACKS:
        if pack["hius"] == pack_hius and pack["price_usd"] is not None:
            return float(pack["price_usd"])
    raise InvalidHiuPack(pack_hius)


async def initiate_paystack_topup(*, org_id: str, email: str, pack_hius: int) -> str:
    """Returns the hosted authorization_url to redirect the org admin to."""
    price_usd = _pack_price_usd(pack_hius)
    reference = f"hiu-topup-{uuid.uuid4().hex}"

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            "https://api.paystack.co/transaction/initialize",
            headers={"Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}"},
            json={
                "email": email,
                "amount": round(price_usd * 100),  # Paystack requires the amount in subunits (cents)
                "currency": "USD",
                "reference": reference,
                "metadata": {"org_id": org_id, "hiu_amount": pack_hius},
                "callback_url": f"{settings.FRONTEND_BASE_URL}/billing/topup/complete",
            },
        )
    resp.raise_for_status()
    body = resp.json()
    if not body.get("status"):
        raise RuntimeError(f"Paystack transaction initialization failed: {body.get('message')}")
    return body["data"]["authorization_url"]


async def initiate_stripe_topup(*, org_id: str, pack_hius: int) -> str:
    """Returns the hosted Checkout Session URL to redirect the org admin to."""
    price_usd = _pack_price_usd(pack_hius)

    # Stripe's API is form-encoded, not JSON — including for nested/array params (line_items,
    # metadata), which use PHP-style bracket keys rather than a nested JSON body.
    form = {
        "mode": "payment",
        "success_url": f"{settings.FRONTEND_BASE_URL}/billing/topup/complete?session_id={{CHECKOUT_SESSION_ID}}",
        "cancel_url": f"{settings.FRONTEND_BASE_URL}/billing/topup/cancelled",
        "line_items[0][price_data][currency]": "usd",
        "line_items[0][price_data][product_data][name]": f"{pack_hius} HIVA Intelligence Units",
        "line_items[0][price_data][unit_amount]": str(round(price_usd * 100)),
        "line_items[0][quantity]": "1",
        "metadata[org_id]": org_id,
        "metadata[hiu_amount]": str(pack_hius),
    }

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            "https://api.stripe.com/v1/checkout/sessions",
            headers={"Authorization": f"Bearer {settings.STRIPE_SECRET_KEY}"},
            data=form,
        )
    resp.raise_for_status()
    return resp.json()["url"]
