"""Billing service: plan enforcement and usage tracking."""

import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.billing import BillingPlan, UsageRecord
from app.models.conversation import Conversation, Message
from app.models.document import Document
from app.models.organization import Organization


async def get_org_usage(
    db: AsyncSession,
    org_id: uuid.UUID,
    period_start: datetime,
    period_end: datetime,
) -> dict:
    """Get usage metrics for an organization in a billing period."""
    # Message count
    msg_count = (await db.execute(
        select(func.count(Message.id))
        .join(Conversation)
        .join(Conversation.chatbot)
        .where(
            Conversation.chatbot.has(organization_id=org_id),
            Message.created_at >= period_start,
            Message.created_at < period_end,
        )
    )).scalar() or 0

    # Conversation count
    conv_count = (await db.execute(
        select(func.count(Conversation.id))
        .join(Conversation.chatbot)
        .where(
            Conversation.chatbot.has(organization_id=org_id),
            Conversation.created_at >= period_start,
            Conversation.created_at < period_end,
        )
    )).scalar() or 0

    # Document count
    doc_count = (await db.execute(
        select(func.count(Document.id))
        .join(Document.chatbot)
        .where(
            Document.chatbot.has(organization_id=org_id),
            Document.created_at >= period_start,
            Document.created_at < period_end,
        )
    )).scalar() or 0

    # Load plan if set
    org = (await db.execute(select(Organization).where(Organization.id == org_id))).scalar_one_or_none()
    plan = None
    if org and org.plan_id:
        plan = (await db.execute(select(BillingPlan).where(BillingPlan.id == org.plan_id))).scalar_one_or_none()

    return {
        "organization_id": str(org_id),
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "message_count": msg_count,
        "conversation_count": conv_count,
        "document_count": doc_count,
        "plan": plan,
    }


async def check_message_quota(
    db: AsyncSession,
    org: Organization,
    period_start: datetime,
) -> bool:
    """Check if organization is within its message quota. Returns True if allowed."""
    if not org.plan_id:
        return True  # No plan = no limits

    plan = (await db.execute(select(BillingPlan).where(BillingPlan.id == org.plan_id))).scalar_one_or_none()
    if not plan:
        return True

    msg_count = (await db.execute(
        select(func.count(Message.id))
        .join(Conversation)
        .join(Conversation.chatbot)
        .where(
            Conversation.chatbot.has(organization_id=org.id),
            Message.created_at >= period_start,
        )
    )).scalar() or 0

    return msg_count < plan.max_messages_per_month
