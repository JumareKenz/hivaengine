"""Add org_db_connections table.

Revision ID: 005
Revises: 004
Create Date: 2026-03-29 00:00:00.000000

Security notes
──────────────
• All credential columns store AES-256-GCM ciphertext only.
• Plaintext credentials are never written to this table.
• The conditional unique index (uq_org_primary_active) enforces
  one primary connection per org at the database level.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "005"
down_revision: Union[str, None] = "004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "org_db_connections",
        sa.Column("id", postgresql.UUID(), nullable=False),
        sa.Column("org_id", postgresql.UUID(), nullable=False),
        sa.Column("display_name", sa.String(255), nullable=False),
        sa.Column("db_type", sa.String(32), nullable=False),
        # Encrypted credential fields
        sa.Column("host_encrypted", sa.Text(), nullable=False),
        sa.Column("port", sa.SmallInteger(), nullable=False),
        sa.Column("database_name_encrypted", sa.Text(), nullable=False),
        sa.Column("username_encrypted", sa.Text(), nullable=False),
        sa.Column("encrypted_password", sa.Text(), nullable=False),
        sa.Column("encryption_key_id", sa.Text(), nullable=False),
        # SSL
        sa.Column("ssl_mode", sa.String(32), nullable=False, server_default="require"),
        sa.Column("ssl_ca_cert_encrypted", sa.Text(), nullable=True),
        # Driver-specific extras
        sa.Column("extra_options", postgresql.JSONB(), nullable=True),
        # State
        sa.Column("is_primary", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("status", sa.String(32), nullable=False, server_default="testing"),
        # Diagnostics
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_test_error", sa.Text(), nullable=True),
        # Audit
        sa.Column("created_by", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.ForeignKeyConstraint(
            ["org_id"], ["organizations.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    # org_id lookup (for list queries)
    op.create_index(
        "ix_org_db_conn_org_id",
        "org_db_connections",
        ["org_id"],
    )

    # status filtering
    op.create_index(
        "ix_org_db_conn_status",
        "org_db_connections",
        ["org_id", "status"],
    )

    # Exactly one primary connection per org (partial index — DB-level enforcement)
    op.execute(
        """
        CREATE UNIQUE INDEX uq_org_primary_active
            ON org_db_connections (org_id)
            WHERE is_primary = TRUE AND status <> 'revoked'
        """
    )

    # Display name unique per org (excluding revoked)
    op.execute(
        """
        CREATE UNIQUE INDEX uq_org_display_name
            ON org_db_connections (org_id, display_name)
            WHERE status <> 'revoked'
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_org_display_name")
    op.execute("DROP INDEX IF EXISTS uq_org_primary_active")
    op.drop_index("ix_org_db_conn_status", table_name="org_db_connections")
    op.drop_index("ix_org_db_conn_org_id", table_name="org_db_connections")
    op.drop_table("org_db_connections")
