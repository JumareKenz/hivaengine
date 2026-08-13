"""add async upload warnings and error_message columns

Revision ID: b040cbd9560f
Revises: e9f613513caa
Create Date: 2026-08-09 00:28:52.483696

Upload ingestion moves from one synchronous request to a background task (app/api/v2/data_uploads.py)
that returns immediately with status="ingesting" — the root fix for uploads that used to never
complete within any HTTP timeout at all (see ADR-011's PHI vault round-trip-count finding). Two new
nullable columns on `structured_datasets` give a later `GET /uploads/{id}` somewhere to read the
non-blocking findings a synchronous upload used to return inline, and a real, visible reason when
ingestion fails instead of a dataset silently stuck at "ingesting" forever.

No new GRANT needed — same as e9f613513caa's own columns on this table (adbc3d146b0a's GRANT
already covers hiva_orchestrator_app at the table level, not per-column).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'b040cbd9560f'
down_revision: Union[str, Sequence[str], None] = 'e9f613513caa'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("structured_datasets", sa.Column("warnings", postgresql.JSONB(), nullable=True))
    op.add_column("structured_datasets", sa.Column("error_message", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("structured_datasets", "error_message")
    op.drop_column("structured_datasets", "warnings")
