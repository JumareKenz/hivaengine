"""create structured ingestion tables

Revision ID: d208db7f92e3
Revises: 7d6402d21e83
Create Date: 2026-08-04 17:32:49.883077

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'd208db7f92e3'
down_revision: Union[str, Sequence[str], None] = '7d6402d21e83'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Phase B structured-data ingestion (uploaded CSV/Excel). A HIVA-owned JSONB-row store, not a
    write path into tenant SQL connections — see the Hivadox build plan's Phase B rationale: the
    existing data.query pipeline is deliberately, defense-in-depth read-only (session-level
    read-only transactions + a SQL sanitizer), and the app's own least-privilege DB role
    (hiva_orchestrator_app) deliberately has no runtime CREATE TABLE/GRANT rights, ruling out
    dynamic per-upload typed tables. `row_data JSONB` mirrors how `audit_events.details` and
    `messages.content` already hold variable-shape data in this same database.
    """
    op.create_table(
        'structured_datasets',
        sa.Column('dataset_id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('tenant_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('display_name', sa.String(length=255), nullable=False),
        sa.Column('source_filename', sa.String(length=500), nullable=False),
        sa.Column('file_hash', sa.Text(), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False, server_default='pending_confirmation'),
        sa.Column('row_count', sa.Integer(), nullable=True),
        sa.Column('created_by', sa.String(length=128), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    )
    op.create_index('ix_structured_datasets_tenant', 'structured_datasets', ['tenant_id'])
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON structured_datasets TO hiva_orchestrator_app")

    op.create_table(
        'structured_dataset_columns',
        sa.Column('dataset_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('column_name', sa.String(length=255), nullable=False),
        sa.Column('inferred_type', sa.String(length=32), nullable=False),
        sa.Column('classification', sa.String(length=32), nullable=False),  # reuses ADR-011's taxonomy
        sa.Column('transform_strategy', sa.String(length=32), nullable=False),
        sa.PrimaryKeyConstraint('dataset_id', 'column_name'),
        sa.ForeignKeyConstraint(['dataset_id'], ['structured_datasets.dataset_id']),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON structured_dataset_columns TO hiva_orchestrator_app")

    op.create_table(
        'structured_dataset_rows',
        sa.Column('dataset_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('row_index', sa.Integer(), nullable=False),
        sa.Column('row_data', postgresql.JSONB(), nullable=False),  # already de-identified at write time
        sa.PrimaryKeyConstraint('dataset_id', 'row_index'),
        sa.ForeignKeyConstraint(['dataset_id'], ['structured_datasets.dataset_id']),
    )
    op.create_index('ix_structured_dataset_rows_dataset', 'structured_dataset_rows', ['dataset_id'])
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON structured_dataset_rows TO hiva_orchestrator_app")


def downgrade() -> None:
    op.execute("REVOKE ALL ON structured_dataset_rows FROM hiva_orchestrator_app")
    op.drop_index('ix_structured_dataset_rows_dataset', table_name='structured_dataset_rows')
    op.drop_table('structured_dataset_rows')

    op.execute("REVOKE ALL ON structured_dataset_columns FROM hiva_orchestrator_app")
    op.drop_table('structured_dataset_columns')

    op.execute("REVOKE ALL ON structured_datasets FROM hiva_orchestrator_app")
    op.drop_index('ix_structured_datasets_tenant', table_name='structured_datasets')
    op.drop_table('structured_datasets')
