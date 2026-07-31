"""
The real backing store for connector selection — replaces the Phase A dev-only
`ADMIN_CHAT_DEV_API_KEY`/`connector_hint`-only setup. `config` holds non-secret parameters
(base_url, an admin_chat connection_id to delegate to, a chatbot_platform org/chatbot id for the
documents connector, an OpenAPI spec URL for a REST API connector). `secret_encrypted` holds
anything sensitive (API keys, tokens) Fernet-encrypted at rest by app/core/crypto.py — never
plaintext in this table, and never the same encryption key/scheme as admin_chat's
CredentialCrypto (this table owns connections the orchestrator itself manages directly; it does
NOT duplicate credentials admin_chat's DynamicConnectionManager already encrypts for its own
connections — those are referenced by id via `config.admin_chat_connection_id`, not copied here).
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Connection(Base):
    __tablename__ = "connections"

    connection_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    connector_type: Mapped[str] = mapped_column(String(64))  # "universal_sql" | "dhis2" | "rest_api" | "documents"
    display_name: Mapped[str] = mapped_column(String(255))
    config: Mapped[dict] = mapped_column(JSONB, default=dict)
    secret_encrypted: Mapped[str | None] = mapped_column(String, nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
