"""State deployment configuration model."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, String, Text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class StateDeployment(Base):
    __tablename__ = "state_deployments"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    state_code: Mapped[str] = mapped_column(String(10), unique=True, nullable=False, index=True)
    state_name: Mapped[str] = mapped_column(String(100), nullable=False)

    # WhatsApp channel config
    whatsapp_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    whatsapp_phone_number_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    whatsapp_access_token_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Feature flags per state
    feature_voice: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    feature_triage: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    feature_nl_to_sql: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    feature_whatsapp: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    feature_clinical_pph: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Languages enabled for this state (ISO 639-1 + ng variants: en, ha, yo, ig, pcm)
    enabled_languages: Mapped[list] = mapped_column(
        ARRAY(String(10)), nullable=False, default=list
    )

    # Arbitrary extra config (chatbot slugs, custom thresholds, etc.)
    extra_config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)

    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
