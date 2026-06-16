"""Platform settings schemas."""

import uuid
from datetime import datetime
from typing import Any, Optional
from pydantic import BaseModel, Field


class SettingResponse(BaseModel):
    id: uuid.UUID
    key: str
    value: str
    value_type: str
    description: Optional[str]
    updated_by_email: Optional[str]
    updated_at: datetime

    model_config = {"from_attributes": True}


class SettingUpsert(BaseModel):
    value: Any
    value_type: str = Field(default="string", pattern="^(string|number|boolean|json)$")
    description: Optional[str] = None


class SettingsListResponse(BaseModel):
    settings: list[SettingResponse]
    total: int
