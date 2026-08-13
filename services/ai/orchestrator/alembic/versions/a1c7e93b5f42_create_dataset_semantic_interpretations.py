"""create dataset_semantic_interpretations

Revision ID: a1c7e93b5f42
Revises: 6d16fc5dd9dd
Create Date: 2026-08-11 15:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'a1c7e93b5f42'
down_revision: Union[str, Sequence[str], None] = '6d16fc5dd9dd'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Semantic memory for the reasoning engine (app/core/semantic/).

    Persisting rather than caching in-process is what makes the engine affordable: interpreting a
    metric costs a model call and up to three database probes, and the service runs multiple uvicorn
    workers, so an in-process cache alone would re-derive the same semantics once per worker per
    restart. A dataset's rows are immutable after ingestion, so an interpretation stays true for the
    life of the dataset and there is nothing to invalidate.

    (dataset_id, target, version) rather than (dataset_id, target): revisions accumulate. The read
    path takes the highest version; the earlier rows exist so that a changed conclusion can be shown
    to be a changed conclusion.

    UPDATE is deliberately NOT granted. Nothing in this design edits an interpretation in place — a
    new belief is a new version — so withholding it makes the append-only intent structural rather
    than conventional. DELETE is granted for the erasure path only.
    """
    op.create_table(
        'dataset_semantic_interpretations',
        # ON DELETE CASCADE, and it is load-bearing rather than tidy: without it this table holds a
        # dataset hostage. Caught immediately by the existing suite's teardown, but the path that
        # matters is `fabric/user_erasure.py` — a deletion request that cannot complete because an
        # interpretation of the data still references it would be a compliance failure caused by a
        # cache. Semantic understanding is derived FROM a dataset and has no meaning without it.
        sa.Column('dataset_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('structured_datasets.dataset_id', ondelete='CASCADE'),
                  primary_key=True),
        sa.Column('target', sa.String(length=255), primary_key=True),
        sa.Column('version', sa.Integer(), primary_key=True),
        sa.Column('target_kind', sa.String(length=16), nullable=False, server_default='metric'),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='uncertain'),
        sa.Column('confidence', sa.Float(), nullable=False, server_default='0'),
        sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    )
    op.create_index(
        'ix_dataset_semantic_interpretations_dataset',
        'dataset_semantic_interpretations', ['dataset_id'],
    )
    op.execute(
        "GRANT SELECT, INSERT, DELETE ON dataset_semantic_interpretations "
        "TO hiva_orchestrator_app"
    )


def downgrade() -> None:
    op.execute("REVOKE ALL ON dataset_semantic_interpretations FROM hiva_orchestrator_app")
    op.drop_index('ix_dataset_semantic_interpretations_dataset',
                  table_name='dataset_semantic_interpretations')
    op.drop_table('dataset_semantic_interpretations')
