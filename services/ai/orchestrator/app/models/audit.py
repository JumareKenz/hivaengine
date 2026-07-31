"""
Blueprint 07-auth-multitenancy-governance.md §7.4 — one unified audit stream, preserving the
hash-chain property from admin_chat's `query_audit_log` (the strongest tamper-evidence primitive
found in the existing codebase) instead of adding a fourth uncoordinated audit table alongside
admin_chat's, chatbot_platform's, and super_admin's. The chain itself is computed and verified
by app/governance/audit.py, not by the model — a model can't stop someone with DB access from
inserting out of order, but the write path (single writer, append-only) makes tampering evident.
"""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Identity, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AuditEvent(Base):
    __tablename__ = "audit_events"

    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Chain-ordering key — NOT created_at. Postgres's now() returns the same value for every
    # statement inside one transaction, so multiple audit events written in the same request's
    # transaction (the normal case: one per tool call in a turn) can tie on created_at, making
    # "ORDER BY created_at DESC LIMIT 1" pick an arbitrary row instead of the actual most recent
    # one — confirmed by running app/governance/audit.py's chain-building against real Postgres,
    # where it produced a fork. A GENERATED ALWAYS AS IDENTITY column is monotonic regardless.
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), unique=True, nullable=False)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    actor_type: Mapped[str] = mapped_column(String(16))  # "user" | "agent" | "workflow"
    actor_id: Mapped[str] = mapped_column(String(128))
    action: Mapped[str] = mapped_column(String(128))
    resource_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resource_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    prev_hash: Mapped[str] = mapped_column(Text)
    row_hash: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    # REVOKE UPDATE, DELETE ON audit_events FROM hiva_app; — applied in the migration, mirroring
    # admin_chat's write-only role pattern (migration 001_create_org_tables.py).
