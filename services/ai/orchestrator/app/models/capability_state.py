"""
The persisted half of platform-admin capability lifecycle (enable/disable/rollback) —
`shared/fabric/ports/lifecycle.py`'s `LifecycleStore` port, backed by Postgres so the state
survives a restart. See `app/fabric/host.py` for where this is checked and
`docs/platform/adr/ADR-007*.md` for why the admin gate needs no new auth mechanism.

No tenant_id column: unlike every other table in this service, this one is platform-wide by
design — an operator disabling `claimify.vet_claim@1.0.0` disables it for every tenant, which is
the entire point of an emergency kill switch. Mutable, unlike `audit_events`: toggling the state
IS the feature, so this table is granted full CRUD rather than append-only (see the paired grants
migration).

No row for a (name, version) means enabled — this table only ever records exceptions to the
default. That is why introducing it needs no backfill: every capability that existed before this
migration keeps working exactly as it did, with zero rows referencing it.
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class CapabilityState(Base):
    __tablename__ = "capability_states"
    __table_args__ = (
        UniqueConstraint("capability_name", "capability_version", name="uq_capability_states_name_version"),
    )

    state_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    capability_name: Mapped[str] = mapped_column(String(128), index=True)
    capability_version: Mapped[str] = mapped_column(String(32))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_by: Mapped[str] = mapped_column(String(128))  # actor id from the admin JWT, for the audit trail
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
