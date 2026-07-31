"""Blueprint 07-auth-multitenancy-governance.md §7.2 — the identity bridge, not a replacement
for admin_chat.orgs or chatbot_platform.organizations. Those stay the source of truth in their
own services; this table just gives the orchestrator one tenant_id to key everything else on."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Tenant(Base):
    __tablename__ = "tenants"

    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    display_name: Mapped[str] = mapped_column(String(255))
    admin_chat_org_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Unique + indexed: this is the JWT `org_id` claim (chatbot_platform issues tokens per the
    # auth research — admin_chat/chatbot_platform verify, don't mint), so it's the lookup key
    # app/repositories/tenant_repo.py's get-or-create uses on every authenticated request.
    chatbot_platform_org_id: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True, index=True)
    state_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
