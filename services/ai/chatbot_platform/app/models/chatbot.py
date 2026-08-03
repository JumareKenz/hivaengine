"""Chatbot model with lifecycle states and RAG configuration."""

import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Enum, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSON, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class ChatbotStatus(str, enum.Enum):
    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"
    ARCHIVED = "archived"


class Chatbot(Base):
    __tablename__ = "chatbots"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    status: Mapped[ChatbotStatus] = mapped_column(Enum(ChatbotStatus, values_callable=lambda x: [e.value for e in x]), default=ChatbotStatus.DRAFT)

    # Persona
    system_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    welcome_message: Mapped[str] = mapped_column(Text, default="Hello! How can I help you today?")
    fallback_message: Mapped[str] = mapped_column(Text, default="I don't have information about that. Please contact support.")

    # Branding
    brand_color: Mapped[str] = mapped_column(String(7), default="#2563eb")

    # RAG configuration
    temperature: Mapped[float] = mapped_column(Float, default=0.1)
    top_k: Mapped[int] = mapped_column(Integer, default=7)
    min_confidence: Mapped[float] = mapped_column(Float, default=0.5)
    enable_citations: Mapped[bool] = mapped_column(Boolean, default=True)
    enable_grounding: Mapped[bool] = mapped_column(Boolean, default=True)
    strict_domain: Mapped[bool] = mapped_column(Boolean, default=True)

    # Domain keywords for query classification
    domain_keywords: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Agentic routing override: 'auto' | 'force_agentic' | 'force_passive'
    agent_mode: Mapped[str] = mapped_column(String(20), nullable=False, server_default="auto", default="auto")

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    organization: Mapped["Organization"] = relationship(back_populates="chatbots")  # noqa: F821
    documents: Mapped[list["Document"]] = relationship(back_populates="chatbot", cascade="all, delete-orphan")  # noqa: F821
    conversations: Mapped[list["Conversation"]] = relationship(back_populates="chatbot", cascade="all, delete-orphan")  # noqa: F821
