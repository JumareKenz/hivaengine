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
from app.schemas.billing import BillingPlanResponse
from app.services import hiu_ledger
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
    i.e. whoever *initiates* the Paystack transaction must set that metadata so this handler can
    read it back. That initiation endpoint does not exist yet in this codebase (there was never
    a real payment-initiation flow behind this webhook, only the unverified stub it replaces) —
    building it requires a real Naira-per-HIU pricing decision this change does not make. Until
    an initiation flow sets that metadata, a charge.success with metadata missing is logged and
    the payment is NOT silently dropped, but no ledger credit happens (nothing to safely infer).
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
    rather than trusting an unverified POST, and expects
    `metadata.org_id`/`metadata.hiu_amount` on the Checkout Session for the same reason —
    no payment-initiation flow setting that metadata exists in this codebase yet.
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
