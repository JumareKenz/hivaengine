"""add long-format metric name and value columns

Revision ID: 6d16fc5dd9dd
Revises: b040cbd9560f
Create Date: 2026-08-09 11:38:15.848816

Long-format detection (app/api/v2/data_uploads.py, app/api/v2/dashboard.py) — a dataset where one
row = one (entity, metric) pair (e.g. Epic Signal's "Metric"/"Value" columns) rather than one
column per metric. Both nullable and set together or not at all: most uploads are the normal
one-column-per-metric shape and have neither. Found live: dashboard insight cards and outliers on
a real Epic Signal upload were blending numbers from unrelated measurements into one pool, and
nothing could ever say WHICH metric a number belonged to, because the "Metric" column naming it was
being pseudonymized (see phi_taxonomy.py's NON_IDENTIFYING_COLUMN_HINTS addition, same date).

No new GRANT needed — same as e9f613513caa's/b040cbd9560f's own columns on this table
(adbc3d146b0a's GRANT already covers hiva_orchestrator_app at the table level, not per-column).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '6d16fc5dd9dd'
down_revision: Union[str, Sequence[str], None] = 'b040cbd9560f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("structured_datasets", sa.Column("metric_name_column", sa.String(255), nullable=True))
    op.add_column("structured_datasets", sa.Column("metric_value_column", sa.String(255), nullable=True))


def downgrade() -> None:
    op.drop_column("structured_datasets", "metric_value_column")
    op.drop_column("structured_datasets", "metric_name_column")
