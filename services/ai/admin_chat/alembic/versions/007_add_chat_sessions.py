"""Add chat_sessions table for DHIS2 chat history persistence.

Revision ID: 007
Revises: 006
Create Date: 2026-06-16
"""
from alembic import op

revision = "007"
down_revision = "006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE IF NOT EXISTS chat_sessions (
        id                      TEXT         PRIMARY KEY DEFAULT gen_random_uuid()::TEXT,
        user_id                 VARCHAR(255) NOT NULL,
        org_id                  TEXT         NOT NULL,
        connection_id           TEXT,
        title                   VARCHAR(255) NOT NULL DEFAULT 'New Chat',
        messages                JSONB        NOT NULL DEFAULT '[]',
        dhis2_context_snapshot  JSONB,
        created_at              TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
        updated_at              TIMESTAMPTZ  NOT NULL DEFAULT NOW()
    )
    """)

    # Index for efficient user-scoped queries sorted by recency
    op.execute("""
    CREATE INDEX IF NOT EXISTS idx_chat_sessions_user_updated
        ON chat_sessions(user_id, updated_at DESC)
    """)

    # Index for org-scoped queries
    op.execute("""
    CREATE INDEX IF NOT EXISTS idx_chat_sessions_org
        ON chat_sessions(org_id)
    """)

    # GIN index for fast JSONB message searches (optional, for future search features)
    op.execute("""
    CREATE INDEX IF NOT EXISTS idx_chat_sessions_messages_gin
        ON chat_sessions USING GIN(messages)
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS chat_sessions")
