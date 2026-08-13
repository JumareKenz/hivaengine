"""
Per-tenant, human-confirmed PHI column classification (ADR-011, migration 5710597355e0).
Append-only: a re-classification writes a new row with `superseded_at` set on the prior current
row, rather than UPDATE-in-place — mirrors `audit_events`' own append-only ethos, and means
`data.suggest_phi_classification`'s history is inspectable, not overwritten.
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class PhiColumnClassification(Base):
    __tablename__ = "phi_column_classifications"

    classification_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    connection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("connections.connection_id"))
    entity_name: Mapped[str] = mapped_column(String(255))
    column_name: Mapped[str] = mapped_column(String(255))
    classification: Mapped[str] = mapped_column(String(32))  # PhiClassification value
    transform_strategy: Mapped[str] = mapped_column(String(32))  # TransformStrategy value
    suggested_by: Mapped[str] = mapped_column(String(16))  # "machine" | "human"
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    confirmed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
