"""Billing endpoints: plans, usage, webhooks."""

import hashlib
import hmac
import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Optional

from app.api.deps import get_db, get_current_org, require_platform_admin
from app.core.config import settings
from app.models.billing import BillingPlan
from app.models.organization import Organization
from app.schemas.billing import BillingPlanResponse, TopupRequest, TopupResponse
from app.services import hiu_ledger, payment_client
from app.services.billing_service import get_org_usage

logger = logging.getLogger("hiva.billing")

router = APIRouter(prefix="/billing", tags=["billing"])


@router.get("/plans", response_model=list[BillingPlanResponse])
async def list_plans(
    _: bool = Depends(require_platform_admin),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(BillingPlan).order_by(BillingPlan.price_monthly))
    return result.scalars().all()


@router.get("/organizations/{org_id}/usage")
async def organization_usage(
    org_id: uuid.UUID,
    org: Organization = Depends(get_current_org),
    db: AsyncSession = Depends(get_db),
):
    if org.id != org_id:
        raise HTTPException(status_code=403, detail="Access denied")

    now = datetime.now(timezone.utc)
    period_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return await get_org_usage(db, org_id, period_start, now)


@router.get("/hiu-balance")
async def get_hiu_balance(
    org: Organization = Depends(get_current_org),
    db: AsyncSession = Depends(get_db),
):
    """The org's current real-time HIU balance — the same number the ledger's atomic
    conditional-UPDATE gate (hiu_ledger.debit) checks against on every metered call. Org-
    facing counterpart to the internal-only GET /internal/hiu/balance/{org_id} (gated by
    X-Internal-Secret, meant for cross-service reads, not something a browser can reach)."""
    balance = await hiu_ledger.get_balance(db, str(org.id))
    return {"balance": balance}


@router.get("/hiu-usage")
async def get_hiu_usage(
    org: Organization = Depends(get_current_org),
    db: AsyncSession = Depends(get_db),
):
    """Everything the Settings > Usage page's quota bar needs: for a free-plan org, its daily
    allowance/used/reset time; for a paid org (daily_allowance is null), just the running
    balance — there's no fixed ceiling to draw a bar against once real HIU has been bought."""
    summary = await hiu_ledger.get_usage_summary(db, str(org.id))
    return {
        "balance": summary.balance,
        "daily_allowance": summary.daily_allowance,
        "daily_used": summary.daily_used,
        "resets_at": summary.resets_at,
    }


@router.post("/topup", response_model=TopupResponse)
async def initiate_topup(
    body: TopupRequest,
    org: Organization = Depends(get_current_org),
):
    """Starts a real payment for a HIU pack — returns a hosted checkout URL (Paystack's
    authorization_url / Stripe's Checkout Session url) to redirect the org admin to. Nothing
    is credited here: the ledger is only credited once the corresponding webhook below receives
    a verified success event carrying the org_id/hiu_amount metadata this call embeds. Only
    packs listed in shared/hiu/costs.py's HIU_PACKS are sellable (see payment_client.py's
    docstring for why an arbitrary caller-supplied amount is never accepted here)."""
    try:
        if body.provider == "paystack":
            if not settings.PAYSTACK_SECRET_KEY:
                raise HTTPException(status_code=503, detail="PAYSTACK_SECRET_KEY is not configured")
            checkout_url = await payment_client.initiate_paystack_topup(
                org_id=str(org.id), email=org.contact_email, pack_hius=body.pack_hius,
            )
        else:
            if not settings.STRIPE_SECRET_KEY:
                raise HTTPException(status_code=503, detail="STRIPE_SECRET_KEY is not configured")
            checkout_url = await payment_client.initiate_stripe_topup(
                org_id=str(org.id), pack_hius=body.pack_hius,
            )
    except payment_client.InvalidHiuPack:
        raise HTTPException(
            status_code=422,
            detail=f"{body.pack_hius} is not a valid HIU pack size. See GET /billing/topup/packs.",
        )

    return TopupResponse(checkout_url=checkout_url)


@router.get("/topup/packs")
async def list_topup_packs():
    """The published, sellable HIU pack price list — the only pack_hius values POST /billing/
    topup will accept. Straight from shared/hiu/costs.py's HIU_PACKS, not duplicated here."""
    from shared.hiu import HIU_PACKS  # lazy: shared may be unmounted locally

    return [pack for pack in HIU_PACKS if pack["price_usd"] is not None]


@router.post("/webhooks/paystack")
async def paystack_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
    x_paystack_signature: Optional[str] = Header(None),
):
    """Handle Paystack payment webhooks — verified, and credits the HIU ledger on success.

    Verification: Paystack signs the raw request body with HMAC-SHA512 using the account's
    secret key, sent in `x-paystack-signature`. Previously there was no verification at all —
    anyone who knew this URL could POST a fake charge.success event and get free credit; that
    gap is closed here, not carried forward.

    HIU crediting expects `data.metadata.org_id` and `data.metadata.hiu_amount` on the charge —
    set by POST /billing/topup (provider=paystack; see payment_client.py), the only path that
    initiates a real Paystack transaction in this codebase. A charge.success whose metadata is
    missing anyway (e.g. a transaction created outside that endpoint) is logged and the payment
    is NOT silently dropped, but no ledger credit happens (nothing to safely infer).
    """
    raw_body = await request.body()

    if not settings.PAYSTACK_SECRET_KEY:
        raise HTTPException(status_code=503, detail="PAYSTACK_SECRET_KEY is not configured")

    expected_signature = hmac.new(
        settings.PAYSTACK_SECRET_KEY.encode(), raw_body, hashlib.sha512
    ).hexdigest()
    if not x_paystack_signature or not hmac.compare_digest(expected_signature, x_paystack_signature):
        logger.warning("Paystack webhook rejected: signature mismatch")
        raise HTTPException(status_code=401, detail="Invalid Paystack signature")

    body = await request.json()
    event = body.get("event", "")

    if event == "charge.success":
        data = body.get("data", {})
        metadata = data.get("metadata") or {}
        org_id = metadata.get("org_id")
        hiu_amount = metadata.get("hiu_amount")
        reference = data.get("reference")

        if not org_id or not hiu_amount:
            logger.warning(
                "Paystack charge.success (reference=%s) has no org_id/hiu_amount metadata — "
                "no HIU credited. A payment-initiation flow that sets this metadata does not "
                "exist yet in this codebase.",
                reference,
            )
        else:
            new_balance = await hiu_ledger.credit(
                db, str(org_id), int(hiu_amount), reason="paystack_topup", reference=reference,
            )
            logger.info(
                "Paystack top-up credited: org=%s amount=%s reference=%s new_balance=%s",
                org_id, hiu_amount, reference, new_balance,
            )

    return {"status": "ok"}


@router.post("/webhooks/stripe")
async def stripe_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
    stripe_signature: Optional[str] = Header(None, alias="Stripe-Signature"),
):
    """Handle Stripe payment webhooks — verified, and credits the HIU ledger on success.

    Same posture as paystack_webhook above: verifies Stripe's signature (HMAC-SHA256 over
    `{timestamp}.{raw_body}` using the webhook signing secret, per Stripe's documented scheme)
    rather than trusting an unverified POST, and expects `metadata.org_id`/`metadata.hiu_amount`
    on the Checkout Session — set by POST /billing/topup (provider=stripe; see
    payment_client.py), the only path that creates a real Stripe Checkout Session here.
    """
    raw_body = await request.body()

    if not settings.STRIPE_WEBHOOK_SECRET:
        raise HTTPException(status_code=503, detail="STRIPE_WEBHOOK_SECRET is not configured")

    if not stripe_signature:
        raise HTTPException(status_code=401, detail="Missing Stripe-Signature header")

    parts = dict(p.split("=", 1) for p in stripe_signature.split(",") if "=" in p)
    timestamp, v1 = parts.get("t"), parts.get("v1")
    if not timestamp or not v1:
        raise HTTPException(status_code=401, detail="Malformed Stripe-Signature header")

    signed_payload = f"{timestamp}.".encode() + raw_body
    expected_signature = hmac.new(
        settings.STRIPE_WEBHOOK_SECRET.encode(), signed_payload, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected_signature, v1):
        logger.warning("Stripe webhook rejected: signature mismatch")
        raise HTTPException(status_code=401, detail="Invalid Stripe signature")

    body = await request.json()
    event_type = body.get("type", "")

    if event_type == "checkout.session.completed":
        session_obj = body.get("data", {}).get("object", {})
        metadata = session_obj.get("metadata") or {}
        org_id = metadata.get("org_id")
        hiu_amount = metadata.get("hiu_amount")
        reference = session_obj.get("id")

        if not org_id or not hiu_amount:
            logger.warning(
                "Stripe checkout.session.completed (id=%s) has no org_id/hiu_amount metadata — "
                "no HIU credited.",
                reference,
            )
        else:
            new_balance = await hiu_ledger.credit(
                db, str(org_id), int(hiu_amount), reason="stripe_topup", reference=reference,
            )
            logger.info(
                "Stripe top-up credited: org=%s amount=%s reference=%s new_balance=%s",
                org_id, hiu_amount, reference, new_balance,
            )

    return {"status": "ok"}
