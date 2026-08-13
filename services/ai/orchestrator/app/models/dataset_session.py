"""Named intermediate results that survive between turns — the SQL analogue of a notebook's
namespace.

A code interpreter keeps a live process, so `fast_routes = df[df.on_time > 0.9]` is still there on
the next turn. Nothing here holds a process: the service runs several workers and restarts on
deploy, so a variable that lived in memory would vanish unpredictably and, worse, would resolve
differently depending on which worker answered.

What persists instead is the *definition* — the validated SELECT that produced the result — which
is re-injected as a CTE whenever a later question refers to it. That makes a variable
reproducible rather than merely remembered: it is recomputed from the current rows every time it
is used, it can be shown to the user verbatim, and it carries no stale copy of the data.
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class DatasetSessionVariable(Base):
    __tablename__ = "dataset_session_variables"
    __table_args__ = (
        UniqueConstraint("session_key", "dataset_id", "name", name="uq_session_variable"),
    )

    variable_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_key: Mapped[str] = mapped_column(String(255), index=True)
    """Who this namespace belongs to. Scoped per user and tenant rather than per conversation:
    an analyst's saved views of a dataset are useful in the next conversation too, and the
    connector layer has no conversation id to key on."""

    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("structured_datasets.dataset_id", ondelete="CASCADE"), index=True
    )
    """CASCADE for the same reason the semantic cache uses it: a variable must never be the thing
    that prevents a dataset from being deleted."""

    name: Mapped[str] = mapped_column(String(64))
    sql: Mapped[str] = mapped_column(Text)
    """The validated SELECT this name stands for. Re-validated on use, never trusted from storage
    alone — a rule tightened after this row was written must apply to it."""

    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
