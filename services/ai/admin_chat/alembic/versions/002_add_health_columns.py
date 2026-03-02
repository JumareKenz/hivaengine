"""Add is_hidden and consecutive_test_failures to org_db_connections.

Revision ID: 002_add_health_columns
Revises:     001_create_org_tables
Create Date: 2026-03-02

Changes
───────
  org_db_connections
    • is_hidden BOOLEAN NOT NULL DEFAULT FALSE
        Hidden rows are legacy/system connections.  They appear in monitoring
        but are excluded from the user-facing GET /connections list.
    • consecutive_test_failures SMALLINT NOT NULL DEFAULT 0
        Tracks back-to-back health-check failures.  Reset to 0 on success.
        Health monitor sets status='error' when this reaches 3.
"""

from alembic import op

revision = "002_add_health_columns"
down_revision = "001_create_org_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE org_db_connections
            ADD COLUMN IF NOT EXISTS is_hidden BOOLEAN NOT NULL DEFAULT FALSE
    """)
    op.execute("""
        ALTER TABLE org_db_connections
            ADD COLUMN IF NOT EXISTS consecutive_test_failures SMALLINT NOT NULL DEFAULT 0
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_org_conn_hidden
            ON org_db_connections(org_id, is_hidden)
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_org_conn_hidden")
    op.execute("ALTER TABLE org_db_connections DROP COLUMN IF EXISTS is_hidden")
    op.execute("ALTER TABLE org_db_connections DROP COLUMN IF EXISTS consecutive_test_failures")
