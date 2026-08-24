"""Add daily_allowance/daily_used/last_reset_date to hiu_balances.

Revision ID: 017
Revises: 016
Create Date: 2026-08-24 12:00:00.000000

Why
───
The self-service setup flow's free-tier orgs need a resetting daily HIU quota ("50 HIU/day,
till tomorrow when exhausted") rather than the one-time lump credit they got before. See
app/models/hiu.py's HiuBalance.daily_allowance docstring and app/services/hiu_ledger.py's
debit() for how these three columns are used — daily_allowance is NULL for every existing
(paid/no-cap) org, so this migration changes no existing org's billing behavior.

Idempotent (checks before altering), matching 015/016's safety posture.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "017"
down_revision: Union[str, None] = "016"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'hiu_balances' AND column_name = 'daily_allowance'
            ) THEN
                ALTER TABLE hiu_balances ADD COLUMN daily_allowance INTEGER NULL;
            END IF;

            IF NOT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'hiu_balances' AND column_name = 'daily_used'
            ) THEN
                ALTER TABLE hiu_balances ADD COLUMN daily_used INTEGER NOT NULL DEFAULT 0;
            END IF;

            IF NOT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'hiu_balances' AND column_name = 'last_reset_date'
            ) THEN
                ALTER TABLE hiu_balances ADD COLUMN last_reset_date DATE NULL;
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE hiu_balances DROP COLUMN IF EXISTS last_reset_date")
    op.execute("ALTER TABLE hiu_balances DROP COLUMN IF EXISTS daily_used")
    op.execute("ALTER TABLE hiu_balances DROP COLUMN IF EXISTS daily_allowance")
