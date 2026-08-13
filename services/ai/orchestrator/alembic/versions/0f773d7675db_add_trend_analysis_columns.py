"""Add reporting-period + supersession columns for Hivadox Trend Analysis (Phase 4).

Revision ID: 0f773d7675db
Revises: 059c0cba1432
Create Date: 2026-08-05 00:00:00.000000

`structured_datasets` had zero versioning/period concept before this — unlike
`phi_column_classifications`, which already uses an append-only `superseded_at` pattern for its own
re-classification history. `reporting_period_start`/`reporting_period_end` (nullable, either
uploader-supplied at upload time or inferred from a detected date column's min/max) let two uploads
be recognized as "the same report, different periods." `supersedes_dataset_id` (nullable self-FK)
is an explicit, uploader-asserted "this replaces/extends that" link — never inferred, since guessing
wrong here would silently mis-attribute one dataset's trend to another.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0f773d7675db"
down_revision: Union[str, None] = "059c0cba1432"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("structured_datasets", sa.Column("reporting_period_start", sa.DateTime(timezone=True), nullable=True))
    op.add_column("structured_datasets", sa.Column("reporting_period_end", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "structured_datasets",
        sa.Column("supersedes_dataset_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("structured_datasets.dataset_id"), nullable=True),
    )
    op.create_index("ix_structured_datasets_supersedes", "structured_datasets", ["supersedes_dataset_id"])


def downgrade() -> None:
    op.drop_index("ix_structured_datasets_supersedes", table_name="structured_datasets")
    op.drop_column("structured_datasets", "supersedes_dataset_id")
    op.drop_column("structured_datasets", "reporting_period_end")
    op.drop_column("structured_datasets", "reporting_period_start")
