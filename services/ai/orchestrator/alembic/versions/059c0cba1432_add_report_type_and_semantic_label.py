"""Add report_type + semantic_label columns for Hivadox Upload Manager (Phase 1).

Revision ID: 059c0cba1432
Revises: d208db7f92e3
Create Date: 2026-08-05 00:00:00.000000

`structured_datasets.report_type` (nullable) and `structured_dataset_columns.semantic_label`
(nullable) — both machine-suggested via a new LLM classification step (app/core/
report_classification.py), orthogonal to the existing PHI `classification`/`transform_strategy`
columns (a column can be both semantic_label="Provider Name" and classification=
"direct_identifier" — different concerns on the same column). No new GRANT needed: these are
columns on existing tables already granted to hiva_orchestrator_app.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "059c0cba1432"
down_revision: Union[str, None] = "d208db7f92e3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("structured_datasets", sa.Column("report_type", sa.String(64), nullable=True))
    op.add_column("structured_dataset_columns", sa.Column("semantic_label", sa.String(255), nullable=True))


def downgrade() -> None:
    op.drop_column("structured_dataset_columns", "semantic_label")
    op.drop_column("structured_datasets", "report_type")
