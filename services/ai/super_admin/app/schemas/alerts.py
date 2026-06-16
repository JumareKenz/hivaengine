"""System alert schemas."""

import uuid
from datetime import datetime
from typing import Any, Dict, Optional
from pydantic import BaseModel, Field


class AlertCreate(BaseModel):
    severity: str = Field(pattern="^(critical|warning|info)$")
    service: str = Field(max_length=50)
    title: str = Field(max_length=255)
    message: str
    details: Optional[Dict[str, Any]] = None


class AlertResponse(BaseModel):
    id: uuid.UUID
    severity: str
    service: str
    title: str
    message: str
    details: Optional[Dict[str, Any]]
    is_resolved: bool
    resolved_at: Optional[datetime]
    resolved_by_email: Optional[str]
    created_at: datetime

    model_config = {"from_attributes": True}


class AlertResolveRequest(BaseModel):
    resolution_note: Optional[str] = None
