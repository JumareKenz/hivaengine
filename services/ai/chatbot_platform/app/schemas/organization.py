"""Organization and API key schemas."""

from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.models.organization import API_KEY_SCOPES


class OrganizationCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=255)
    state_code: str = Field(..., min_length=2, max_length=20)
    contact_email: EmailStr
    max_chatbots: int = Field(default=5, ge=1, le=100)
    plan_id: Optional[UUID] = None


class OrganizationUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=2, max_length=255)
    contact_email: Optional[EmailStr] = None
    is_active: Optional[bool] = None
    is_public_facing: Optional[bool] = None
    max_chatbots: Optional[int] = Field(None, ge=1, le=100)
    plan_id: Optional[UUID] = None
    hip_agency_id: Optional[int] = Field(
        None, description="Links this org to a HIP MySQL claims database agency_id"
    )
    can_reidentify_phi: Optional[bool] = Field(
        None, description="Grants the orchestrator's data.reidentify capability via a phi_reidentify JWT role"
    )


class OrganizationResponse(BaseModel):
    id: UUID
    name: str
    slug: str
    state_code: str
    contact_email: str
    is_active: bool
    is_public_facing: bool = False
    max_chatbots: int
    plan_id: Optional[UUID]
    hip_agency_id: Optional[int] = None
    can_reidentify_phi: bool = False
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class ApiKeyCreate(BaseModel):
    label: str = Field(default="default", max_length=100)
    expires_in_days: Optional[int] = Field(None, ge=1, le=365)
    scope: Optional[list[str]] = Field(
        None,
        description=(
            f"Restrict this key to specific product surfaces: {', '.join(API_KEY_SCOPES)}. "
            "Omit (or pass null) for an unrestricted key, unchanged from today's behavior."
        ),
    )
    chatbot_id: Optional[UUID] = Field(
        None,
        description=(
            "Further restrict a 'chatbots'/'documents'-scoped key to one specific chatbot "
            "(e.g. a partner embedding one org's HivaDox corpus). Ignored for a 'vetting'-only "
            "key, which has no chatbot concept. Must belong to the same org."
        ),
    )

    @field_validator("scope")
    @classmethod
    def _validate_scope(cls, value: Optional[list[str]]) -> Optional[list[str]]:
        if value is None:
            return value
        unknown = sorted(set(value) - set(API_KEY_SCOPES))
        if unknown:
            raise ValueError(
                f"Unknown scope(s) {unknown}; must be a subset of {list(API_KEY_SCOPES)}"
            )
        return value


class ApiKeyResponse(BaseModel):
    id: UUID
    key_prefix: str
    label: str
    is_active: bool
    scope: Optional[list[str]] = None
    chatbot_id: Optional[UUID] = None
    expires_at: Optional[datetime]
    last_used_at: Optional[datetime]
    created_at: datetime

    model_config = {"from_attributes": True}


class ApiKeyCreatedResponse(ApiKeyResponse):
    """Returned only at creation time — includes the raw key."""
    raw_key: str
