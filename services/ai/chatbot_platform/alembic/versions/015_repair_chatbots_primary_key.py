"""Repair a missing PRIMARY KEY on chatbots.id.

Revision ID: 015
Revises: 014
Create Date: 2026-08-21

Migration 001 (the initial schema) already declares `sa.PrimaryKeyConstraint('id')` on
chatbots — this isn't fixing a bug in that migration. It's repairing schema drift found
live: production's chatbots table had no primary key at all despite alembic reporting
001 as applied, discovered when 013's `api_keys.chatbot_id` foreign key (added in this same
release) failed with "there is no unique constraint matching given keys for referenced
table chatbots". However that drift happened, a fresh environment where 001 ran as written
already has this constraint — so this migration checks first and is a no-op there, only
repairing environments (like production was) that don't.

Verified safe against production before writing this migration: 158 rows, zero duplicate
or null ids.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "015"
down_revision: Union[str, None] = "014"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conrelid = 'chatbots'::regclass AND contype = 'p'
            ) THEN
                ALTER TABLE chatbots ADD PRIMARY KEY (id);
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    # Deliberately a no-op: dropping the primary key would just reintroduce the drift this
    # migration repairs, and anything that came to depend on it (013's FK) would break again.
    pass
