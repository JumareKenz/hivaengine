"""Add support_tickets table.

Revision ID: 002
Revises: 001
Create Date: 2026-02-26 00:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "002"
down_revision: Union[str, None] = "001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "support_tickets",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "ticket_number",
            sa.String(length=20),
            nullable=False,
            comment="Human-readable reference, e.g. TKT-A1B2C3D4",
        ),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "priority",
            sa.Enum("low", "medium", "high", "critical", name="ticketpriority"),
            nullable=False,
            server_default="low",
        ),
        sa.Column(
            "status",
            sa.Enum("open", "in_progress", "resolved", "closed", name="ticketstatus"),
            nullable=False,
            server_default="open",
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"], ["organizations.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("ticket_number"),
    )

    op.create_index("ix_tickets_ticket_number", "support_tickets", ["ticket_number"])
    op.create_index("ix_tickets_org_id", "support_tickets", ["organization_id"])
    op.create_index("ix_tickets_status", "support_tickets", ["status"])
    op.create_index("ix_tickets_created_at", "support_tickets", ["created_at"])
    op.create_index(
        "ix_tickets_org_status",
        "support_tickets",
        ["organization_id", "status"],
    )
    op.create_index(
        "ix_tickets_org_created",
        "support_tickets",
        ["organization_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_tickets_org_created", table_name="support_tickets")
    op.drop_index("ix_tickets_org_status", table_name="support_tickets")
    op.drop_index("ix_tickets_created_at", table_name="support_tickets")
    op.drop_index("ix_tickets_status", table_name="support_tickets")
    op.drop_index("ix_tickets_org_id", table_name="support_tickets")
    op.drop_index("ix_tickets_ticket_number", table_name="support_tickets")
    op.drop_table("support_tickets")
    op.execute("DROP TYPE IF EXISTS ticketstatus")
    op.execute("DROP TYPE IF EXISTS ticketpriority")
