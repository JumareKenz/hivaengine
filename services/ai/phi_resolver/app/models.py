"""
`PhiTenantKey`/`PhiTokenVault` are copied verbatim from the orchestrator's
app/models/phi_token_vault.py — same tables, same schema, this service is a second reader against
data the orchestrator's tokenize path still owns writing. `UsedTicket` is new here: single-use
enforcement for resolve tickets (app/tickets.py), so a ticket intercepted within its short TTL
(browser history, a proxy log) can't be replayed more than once.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class PhiTenantKey(Base):
    __tablename__ = "phi_tenant_keys"

    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    wrapped_dek: Mapped[str] = mapped_column(Text)
    hmac_lookup_key_wrapped: Mapped[str] = mapped_column(Text)
    key_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PhiTokenVault(Base):
    __tablename__ = "phi_token_vault"

    token: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("phi_tenant_keys.tenant_id"))
    column_key: Mapped[str] = mapped_column(String(400))  # "{connection_id}:{entity_name}:{column_name}"
    value_lookup_hash: Mapped[str] = mapped_column(Text)  # HMAC-SHA256(value, tenant hmac key)
    encrypted_value: Mapped[str] = mapped_column(Text)  # AES-256-GCM(value, tenant DEK)
    dek_key_version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UsedTicket(Base):
    __tablename__ = "used_tickets"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    redeemed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    """No cleanup job ships with this service — rows are tiny (a UUID + timestamp) and tickets
    expire in seconds, so unbounded growth is slow in practice, but a periodic
    `DELETE FROM used_tickets WHERE redeemed_at < now() - interval '1 day'` cron is a reasonable
    addition once this is running for real."""
