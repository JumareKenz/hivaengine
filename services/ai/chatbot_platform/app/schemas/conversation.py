"""Conversation and message schemas."""

from datetime import datetime
from typing import Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.conversation import MessageRole


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    conversation_id: Optional[UUID] = None
    external_user_id: Optional[str] = None
    channel: str = "web"


class Citation(BaseModel):
    document_id: UUID
    filename: str
    chunk_index: int
    content_preview: str
    score: float


class AgentBlock(BaseModel):
    mode: str
    phase: Optional[str] = None
    confidence: Optional[int] = None
    danger_signs: List[str] = []
    working_diagnosis: Optional[str] = None
    protocol_cited: Optional[str] = None
    document_section: Optional[str] = None
    handover_note: Optional[str] = None
    session_id: str
    turn_count: int
    is_clinical: bool
    degraded: bool = False
    degraded_reason: Optional[str] = None


class ChatResponse(BaseModel):
    conversation_id: UUID
    message_id: UUID
    answer: str
    confidence_level: str
    confidence_score: float
    is_grounded: bool
    citations: List[Citation]
    retrieval_time_ms: int
    generation_time_ms: int
    agent: Optional[AgentBlock] = None


class ConversationResponse(BaseModel):
    id: UUID
    chatbot_id: UUID
    external_user_id: Optional[str]
    channel: str
    message_count: int
    satisfaction_rating: Optional[int]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class MessageResponse(BaseModel):
    id: UUID
    role: MessageRole
    content: str
    confidence_level: Optional[str]
    confidence_score: Optional[float]
    is_grounded: Optional[bool]
    citations_json: Optional[Dict]
    retrieval_time_ms: Optional[int]
    generation_time_ms: Optional[int]
    created_at: datetime

    model_config = {"from_attributes": True}


class ConversationDetailResponse(ConversationResponse):
    messages: List[MessageResponse]


class RatingRequest(BaseModel):
    rating: int = Field(..., ge=1, le=5)
