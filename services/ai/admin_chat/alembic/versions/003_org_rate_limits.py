"""Add per-org rate-limit columns to orgs table.

Revision ID: 003_org_rate_limits
Revises:     002_add_health_columns
Create Date: 2026-03-02

Changes
───────
  orgs
    • chat_rate_limit_per_hour  INT  NOT NULL DEFAULT 60
    • insight_rate_limit_per_hour INT NOT NULL DEFAULT 20

  The existing ``tier`` column (VARCHAR 32) maps to default limits:
    free       → chat 30 / insights 10
    standard   → chat 60 / insights 20   (column default)
    enterprise → configurable via ENTERPRISE_CHAT_RATE_LIMIT / ENTERPRISE_INSIGHT_RATE_LIMIT

  org-level overrides take precedence over tier defaults.
  Use ``UPDATE orgs SET chat_rate_limit_per_hour = 500 WHERE id = '...'``
  to promote an individual org.
"""

from alembic import op

revision = "003_org_rate_limits"
down_revision = "002_add_health_columns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE orgs
            ADD COLUMN IF NOT EXISTS chat_rate_limit_per_hour    INT NOT NULL DEFAULT 60,
            ADD COLUMN IF NOT EXISTS insight_rate_limit_per_hour INT NOT NULL DEFAULT 20
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE orgs DROP COLUMN IF EXISTS chat_rate_limit_per_hour")
    op.execute("ALTER TABLE orgs DROP COLUMN IF EXISTS insight_rate_limit_per_hour")
