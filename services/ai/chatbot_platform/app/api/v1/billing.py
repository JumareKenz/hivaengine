"""Billing endpoints: plans, usage, webhooks."""

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, get_current_org, require_platform_admin
from app.models.billing import BillingPlan
from app.models.organization import Organization
from app.schemas.billing import BillingPlanResponse
from app.services.billing_service import get_org_usage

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
async def paystack_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    """Handle Paystack payment webhooks."""
    body = await request.json()
    event = body.get("event", "")

    if event == "charge.success":
        # Process successful payment
        pass

    return {"status": "ok"}


@router.post("/webhooks/stripe")
async def stripe_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    """Handle Stripe payment webhooks."""
    body = await request.json()
    event_type = body.get("type", "")

    if event_type == "checkout.session.completed":
        # Process successful payment
        pass

    return {"status": "ok"}
