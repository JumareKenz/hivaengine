"""Chatbot schemas."""

from datetime import datetime
from typing import Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.models.chatbot import ChatbotStatus


_AGENT_MODE_VALUES = {"auto", "force_agentic", "force_passive"}


class ChatbotCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=255)
    system_prompt: Optional[str] = None
    welcome_message: str = "Hello! How can I help you today?"
    fallback_message: str = "I don't have information about that. Please contact support."
    brand_color: str = Field(default="#2563eb", pattern=r"^#[0-9a-fA-F]{6}$")
    temperature: float = Field(default=0.1, ge=0.0, le=1.0)
    top_k: int = Field(default=7, ge=1, le=20)
    min_confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    enable_citations: bool = True
    enable_grounding: bool = True
    strict_domain: bool = True
    domain_keywords: Optional[List[str]] = None
    agent_mode: str = Field(default="auto")

    @field_validator("agent_mode")
    @classmethod
    def validate_agent_mode(cls, v: str) -> str:
        if v not in _AGENT_MODE_VALUES:
            raise ValueError(f"agent_mode must be one of {sorted(_AGENT_MODE_VALUES)}")
        return v


class ChatbotUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=2, max_length=255)
    system_prompt: Optional[str] = None
    welcome_message: Optional[str] = None
    fallback_message: Optional[str] = None
    brand_color: Optional[str] = Field(None, pattern=r"^#[0-9a-fA-F]{6}$")
    temperature: Optional[float] = Field(None, ge=0.0, le=1.0)
    top_k: Optional[int] = Field(None, ge=1, le=20)
    min_confidence: Optional[float] = Field(None, ge=0.0, le=1.0)
    enable_citations: Optional[bool] = None
    enable_grounding: Optional[bool] = None
    strict_domain: Optional[bool] = None
    domain_keywords: Optional[List[str]] = None
    agent_mode: Optional[str] = None

    @field_validator("agent_mode")
    @classmethod
    def validate_agent_mode(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in _AGENT_MODE_VALUES:
            raise ValueError(f"agent_mode must be one of {sorted(_AGENT_MODE_VALUES)}")
        return v


class ChatbotResponse(BaseModel):
    id: UUID
    organization_id: UUID
    name: str
    slug: str
    status: ChatbotStatus
    system_prompt: Optional[str]
    welcome_message: str
    fallback_message: Optional[str] = None
    brand_color: str
    temperature: float
    top_k: int
    min_confidence: float
    enable_citations: bool
    enable_grounding: bool
    strict_domain: bool
    domain_keywords: Optional[Dict]
    agent_mode: str = "auto"
    document_count: int = 0
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ChatbotPublicConfig(BaseModel):
    """Public-facing config returned for widget/embed."""
    name: str
    slug: str
    welcome_message: str
    brand_color: str
