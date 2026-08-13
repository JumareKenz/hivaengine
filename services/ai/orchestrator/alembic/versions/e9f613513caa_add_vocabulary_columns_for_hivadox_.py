"""Add org_unit_column + unit columns for Hivadox dashboard's `src` schema vocabulary.

Revision ID: e9f613513caa
Revises: 0f773d7675db
Create Date: 2026-08-07 14:55:26.247653

`structured_datasets.org_unit_column` (nullable) names which column, if any, is this dataset's
org-unit-level dimension ("Department" for Epic Signal-shaped data, "Ward" for DHIS2-shaped data) —
the human-readable label itself is NOT duplicated here, it's derived by reading that column's own
`semantic_label` (already existing, 059c0cba1432) at response-build time, same "one fact, one place"
reasoning that migration's own docstring used for report_type/semantic_label.

`structured_dataset_columns.unit` (nullable) is the one genuinely new per-metric fact
(display name is likewise already covered by `semantic_label`) — a unit of measurement string
("minutes", "%", "NGN") for numeric columns, machine-suggested by a new LLM step
(app/core/report_classification.py::suggest_dataset_vocabulary), same honest-fallback posture as
report_type/semantic_label: null when not confidently inferable, never a guessed default.

No new GRANT needed: both are columns on existing tables already granted to hiva_orchestrator_app
(adbc3d146b0a's GRANT — confirmed via 059c0cba1432's own docstring making the same claim for its
columns on these same two tables).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e9f613513caa'
down_revision: Union[str, Sequence[str], None] = '0f773d7675db'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("structured_datasets", sa.Column("org_unit_column", sa.String(255), nullable=True))
    op.add_column("structured_dataset_columns", sa.Column("unit", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("structured_dataset_columns", "unit")
    op.drop_column("structured_datasets", "org_unit_column")
