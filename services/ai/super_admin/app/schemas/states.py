"""State deployment schemas."""

import uuid
from datetime import datetime
from typing import Dict, List, Optional
from pydantic import BaseModel, Field


class StateDeploymentCreate(BaseModel):
    state_code: str = Field(max_length=10)
    state_name: str = Field(max_length=100)
    whatsapp_number: Optional[str] = Field(default=None, max_length=20)
    whatsapp_phone_number_id: Optional[str] = Field(default=None, max_length=50)
    feature_voice: bool = False
    feature_triage: bool = True
    feature_nl_to_sql: bool = False
    feature_whatsapp: bool = False
    feature_clinical_pph: bool = False
    enabled_languages: List[str] = Field(default=["en"])
    extra_config: Dict = Field(default_factory=dict)


class StateDeploymentUpdate(BaseModel):
    state_name: Optional[str] = None
    whatsapp_number: Optional[str] = None
    whatsapp_phone_number_id: Optional[str] = None
    feature_voice: Optional[bool] = None
    feature_triage: Optional[bool] = None
    feature_nl_to_sql: Optional[bool] = None
    feature_whatsapp: Optional[bool] = None
    feature_clinical_pph: Optional[bool] = None
    enabled_languages: Optional[List[str]] = None
    extra_config: Optional[Dict] = None
    is_active: Optional[bool] = None


class StateDeploymentResponse(BaseModel):
    id: uuid.UUID
    state_code: str
    state_name: str
    whatsapp_number: Optional[str]
    whatsapp_phone_number_id: Optional[str]
    feature_voice: bool
    feature_triage: bool
    feature_nl_to_sql: bool
    feature_whatsapp: bool
    feature_clinical_pph: bool
    enabled_languages: List[str]
    extra_config: Dict
    is_active: bool
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class FeatureToggleRequest(BaseModel):
    enabled: bool
