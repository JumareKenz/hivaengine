"""OrgDbConnection SQLAlchemy model — per-org external database connections."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, SmallInteger, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class OrgDbConnection(Base):
    __tablename__ = "org_db_connections"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    db_type: Mapped[str] = mapped_column(String(32), nullable=False)  # postgresql|mysql|mongodb

    # Which product this connection serves — 'is_primary' is unique per (org_id, purpose), not per
    # org, since one org may need a HivaLink analytics DB AND a HivaTrace claims DB simultaneously
    # (see uq_org_primary_active in alembic/versions/016_add_connection_purpose.py). Default
    # 'analytics' preserves every pre-existing row's behavior unchanged.
    purpose: Mapped[str] = mapped_column(
        String(20), nullable=False, default="analytics"
    )  # analytics | vetting

    # Encrypted credential fields — never stored in plaintext
    host_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    port: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    database_name_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    username_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    encrypted_password: Mapped[str] = mapped_column(Text, nullable=False)
    encryption_key_id: Mapped[str] = mapped_column(Text, nullable=False)

    # SSL / TLS
    ssl_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="require")
    ssl_ca_cert_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Driver-specific extras (e.g. authSource for MongoDB, sslmode options)
    extra_options: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # State
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="testing"
    )  # testing | active | inactive | error | revoked

    # Diagnostics
    last_tested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_test_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Audit
    created_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    # Relationships
    organization: Mapped["Organization"] = relationship(  # noqa: F821
        back_populates="db_connections"
    )
