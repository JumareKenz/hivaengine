"""Organization and API key models."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

# The three product surfaces a scoped API key can be restricted to — one per router that
# authenticates via get_current_org/require_scoped_org: chatbots.py (Hiva Assistant management),
# documents.py (Hivadox document-chat), vetting.py (HivaTrace fraud/anomaly detection). Kept as a
# plain tuple rather than a DB enum so adding a fourth surface later is a one-line change, not a
# migration.
API_KEY_SCOPES: tuple[str, ...] = ("chatbots", "documents", "vetting")

from app.core.database import Base


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    state_code: Mapped[str] = mapped_column(String(20), nullable=False)
    contact_email: Mapped[str] = mapped_column(String(255), nullable=False)
    # bcrypt hash of the login password (nullable: orgs provisioned before Phase 3
    # have no hash and cannot log in until reset by a platform admin)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Role issued in JWT: org_admin | org_viewer
    org_role: Mapped[str] = mapped_column(String(50), nullable=False, default="org_admin")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Gates exposure via the public /api/public/ask gateway. Default false —
    # a platform admin must opt an org in explicitly via PATCH /organizations/{id}.
    is_public_facing: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False, index=True,
    )
    # Maps this org to the HIP MySQL claims database's `agency_id` — nullable, no org is linked
    # by default. Required by GET /api/v1/vetting/claims to scope claim discovery to this org.
    hip_agency_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Grants "phi_reidentify" (in addition to org_role) in every JWT issued for this org — a
    # narrower authorization than org_admin for the orchestrator's data.reidentify capability
    # (ADR-011). Default false: a platform admin must opt an org in explicitly via
    # PATCH /organizations/{id}, same convention as is_public_facing above.
    can_reidentify_phi: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    plan_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("billing_plans.id"), nullable=True)
    max_chatbots: Mapped[int] = mapped_column(Integer, default=5)
    # Seat cap for the new per-person User accounts (Hivadox Phase 0) — same plain-int-column,
    # checked-at-creation-time pattern as max_chatbots above, not synced from BillingPlan.
    max_users: Mapped[int] = mapped_column(Integer, default=10, server_default="10")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    api_keys: Mapped[list["ApiKey"]] = relationship(back_populates="organization", cascade="all, delete-orphan")
    chatbots: Mapped[list["Chatbot"]] = relationship(back_populates="organization", cascade="all, delete-orphan")  # noqa: F821
    support_tickets: Mapped[list["SupportTicket"]] = relationship(back_populates="organization", cascade="all, delete-orphan")  # noqa: F821
    db_connections: Mapped[list["OrgDbConnection"]] = relationship(back_populates="organization", cascade="all, delete-orphan")  # noqa: F821


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    key_prefix: Mapped[str] = mapped_column(String(10), nullable=False)
    label: Mapped[str] = mapped_column(String(100), default="default")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # NULL = unrestricted (every existing key issued before this column existed keeps working
    # against all three surfaces, unchanged). Non-null = only the listed API_KEY_SCOPES values
    # are authorized — the key is rejected with 403 on any other surface.
    scope: Mapped[list[str] | None] = mapped_column(ARRAY(String), nullable=True)
    # Further restricts a "chatbots"/"documents"-scoped key to one specific chatbot (a partner
    # embedding "their HivaDox corpus" or "their Hiva Assistant instance", not every chatbot the
    # org happens to run). NULL = not restricted to one chatbot. Not meaningful for a
    # "vetting"-only key (HivaTrace has no chatbot concept), so left unenforced there.
    chatbot_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("chatbots.id", ondelete="CASCADE"), nullable=True,
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    organization: Mapped["Organization"] = relationship(back_populates="api_keys")
