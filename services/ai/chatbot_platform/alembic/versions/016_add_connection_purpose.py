"""Add purpose column to org_db_connections; re-scope uq_org_primary_active per purpose.

Revision ID: 016
Revises: 015
Create Date: 2026-08-21 18:00:00.000000

Why
───
org_db_connections had no way to distinguish which product a connection serves. is_primary was
enforced as a single flag per org by a DB-level partial unique index (org_id only) — but a real
org needs two simultaneous primaries once HivaTrace (claims vetting, a structurally distinct
schema) reuses this table alongside HivaLink's analytics connections. Without this migration,
registering a HivaTrace connection would silently un-primary (and DB-level conflict with) an
org's existing HivaLink connection.

Idempotent (checks before altering) so a fresh environment where this column already exists
(shouldn't happen, but matches 015's safety posture) is a no-op rather than an error.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "016"
down_revision: Union[str, None] = "015"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'org_db_connections' AND column_name = 'purpose'
            ) THEN
                ALTER TABLE org_db_connections
                    ADD COLUMN purpose VARCHAR(20) NOT NULL DEFAULT 'analytics';
            END IF;
        END $$;
        """
    )

    op.execute("DROP INDEX IF EXISTS uq_org_primary_active")
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_org_primary_active
            ON org_db_connections (org_id, purpose)
            WHERE is_primary = TRUE AND status <> 'revoked'
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_org_primary_active")
    op.execute(
        """
        CREATE UNIQUE INDEX uq_org_primary_active
            ON org_db_connections (org_id)
            WHERE is_primary = TRUE AND status <> 'revoked'
        """
    )
    op.execute("ALTER TABLE org_db_connections DROP COLUMN IF EXISTS purpose")
