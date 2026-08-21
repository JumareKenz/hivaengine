"""Billing schemas."""

from datetime import datetime
from typing import Dict, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.billing import PlanTier


class TopupRequest(BaseModel):
    pack_hius: int = Field(..., description="Must match one of shared/hiu/costs.py's HIU_PACKS tiers exactly")
    provider: Literal["paystack", "stripe"]


class TopupResponse(BaseModel):
    checkout_url: str


class BillingPlanResponse(BaseModel):
    id: UUID
    name: str
    tier: PlanTier
    max_chatbots: int
    max_documents_per_chatbot: int
    max_messages_per_month: int
    max_storage_mb: int
    price_monthly: float
    features_json: Optional[Dict]
    created_at: datetime

    model_config = {"from_attributes": True}


class UsageResponse(BaseModel):
    organization_id: UUID
    period_start: datetime
    period_end: datetime
    message_count: int
    conversation_count: int
    document_count: int
    total_tokens: int
    avg_response_time_ms: float
    plan: Optional[BillingPlanResponse] = None
