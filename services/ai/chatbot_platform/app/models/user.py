"""Per-person accounts within an Organization (Hivadox Phase 0 multi-user).

Before this, `Organization` itself was the login (one email/password/org_role per org — see
`organization.py`). This table adds real per-person accounts underneath an org: an org_admin
invites a User by email, the invitee sets their own password, and gets their own JWT (issued via
the same `VaultTransitSigner.create_access_token` every other token in this stack already uses —
no signer changes needed, since it already takes `user_id`/`org_id`/`org_role` as independent
parameters).

`role` deliberately reuses `Organization.org_role`'s exact two values ("org_admin" | "org_viewer")
— confirmed nothing downstream (the orchestrator's `is_authorized()`, admin_chat's `_check_role`)
cares where the role claim originates, only that it's present and correct.
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    # Nullable until the invite is accepted and a real password is set.
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # "org_admin" | "org_viewer" — same vocabulary as Organization.org_role, see module docstring.
    role: Mapped[str] = mapped_column(String(50), nullable=False, default="org_viewer")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    invited_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    # SHA-256 of the raw invite token — the raw token itself is never stored, only emailed once.
    invite_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    invite_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    invited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    organization: Mapped["Organization"] = relationship(foreign_keys=[org_id])  # noqa: F821
