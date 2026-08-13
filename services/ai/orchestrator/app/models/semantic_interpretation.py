"""
Persisted semantic understanding (migration a1c7e93b5f42).

One row per (dataset, target, version). Versions accumulate rather than overwrite, because a
revised interpretation and one that was always there are different objects to anybody auditing why
the system believes what it believes — "it used to read this as a proportion, and changed its mind
when a probe found the denominator" is the sentence that makes a revision trustworthy, and an
UPDATE erases it.

Keyed by `dataset_id` rather than by tenant: a dataset already belongs to exactly one tenant and
every read path resolves it under tenant scope before reaching here (`get_tenant_dataset`), so
adding a second tenant column would create a way for the two to disagree without adding any
protection they do not already have.
"""

import uuid
from datetime import datetime

from sqlalchemy import Float, ForeignKey, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy import DateTime

from app.core.database import Base


class DatasetSemanticInterpretation(Base):
    __tablename__ = "dataset_semantic_interpretations"

    dataset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("structured_datasets.dataset_id", ondelete="CASCADE"),
        primary_key=True,
    )
    target: Mapped[str] = mapped_column(String(255), primary_key=True)
    """The metric NAME (long-format) or column name this interpretation is about."""
    version: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)

    target_kind: Mapped[str] = mapped_column(String(16), default="metric")
    status: Mapped[str] = mapped_column(String(16), default="uncertain")
    """Denormalized out of `payload` so the trusted/untrusted split is a WHERE clause rather than a
    JSONB scan — reads happen on the hot path of every dataset question."""
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    payload: Mapped[dict] = mapped_column(JSONB)
    """The whole `SemanticInterpretation`, via `to_payload()`. Stored whole rather than shredded
    into columns: readings, alternatives and evidence are read together or not at all, and
    `from_payload` is written to tolerate a payload an older version wrote."""
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
