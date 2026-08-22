"""Organization (health agency) management schemas."""

import uuid
from datetime import datetime
from typing import Optional
from pydantic import BaseModel, EmailStr, Field


class OrgCreate(BaseModel):
    name: str = Field(min_length=2, max_length=255)
    contact_email: EmailStr
    password: str = Field(min_length=8, max_length=255)
    max_chatbots: int = Field(default=5, ge=1, le=50)
    plan_tier: Optional[str] = None


class OrgUpdate(BaseModel):
    name: Optional[str] = Field(default=None, max_length=255)
    contact_email: Optional[EmailStr] = None
    is_active: Optional[bool] = None
    max_chatbots: Optional[int] = Field(default=None, ge=1, le=50)
    state_code: Optional[str] = Field(default=None, max_length=20)


class OrgResponse(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    state_code: str
    contact_email: str
    is_active: bool
    max_chatbots: int
    org_role: str
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class OrgDetail(OrgResponse):
    chatbot_count: int = 0
    active_chatbot_count: int = 0
    conversation_count_30d: int = 0
    message_count_30d: int = 0
    api_key_count: int = 0


class GeneratedApiKey(BaseModel):
    raw_key: str
    prefix: str
    message: str = "Store this key securely — it will not be shown again."


class OrgActivity(BaseModel):
    date: str
    conversation_count: int
    message_count: int
    channel_breakdown: dict[str, int]


class HiuTransactionOut(BaseModel):
    id: uuid.UUID
    delta: int
    balance_after: int
    reason: str
    scope: Optional[str]
    reference: Optional[str]
    created_at: datetime


class OrgHiuDetail(BaseModel):
    org_id: uuid.UUID
    balance: int
    recent_transactions: list[HiuTransactionOut]


class HiuCreditRequest(BaseModel):
    amount: int = Field(gt=0, le=1_000_000)
    reason: str = Field(min_length=1, max_length=255)
