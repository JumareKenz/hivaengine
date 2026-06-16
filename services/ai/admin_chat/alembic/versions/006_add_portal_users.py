"""Add portal_users table for self-service account registration.

Revision ID: 006
Revises: 005
Create Date: 2026-05-06
"""
from alembic import op

revision = "006"
down_revision = "005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE IF NOT EXISTS portal_users (
        id            TEXT         PRIMARY KEY,
        org_id        TEXT         NOT NULL,
        email         VARCHAR(255) NOT NULL,
        display_name  VARCHAR(255),
        password_hash TEXT         NOT NULL,
        is_active     BOOLEAN      NOT NULL DEFAULT TRUE,
        last_login_at TIMESTAMPTZ,
        created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
        updated_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW()
    )
    """)
    op.execute("""
    CREATE UNIQUE INDEX IF NOT EXISTS uq_portal_users_email
        ON portal_users(LOWER(email))
    """)
    op.execute("""
    CREATE INDEX IF NOT EXISTS idx_portal_users_org
        ON portal_users(org_id)
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS portal_users")
