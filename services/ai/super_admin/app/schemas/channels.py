"""WhatsApp channel config schemas (alias over state_deployments)."""

from typing import Optional
from pydantic import BaseModel


class WhatsAppChannelConfig(BaseModel):
    state_code: str
    state_name: str
    whatsapp_number: Optional[str]
    whatsapp_phone_number_id: Optional[str]
    feature_whatsapp: bool
    is_active: bool


class WhatsAppChannelUpdate(BaseModel):
    whatsapp_number: Optional[str] = None
    whatsapp_phone_number_id: Optional[str] = None
    feature_whatsapp: Optional[bool] = None


class WhatsAppTestRequest(BaseModel):
    recipient_number: str
    message: str = "HIVA platform health check — WhatsApp integration active."
