"""create phi column classifications

Revision ID: 5710597355e0
Revises: 5d1366ae7a4d
Create Date: 2026-08-04 16:29:49.325849

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '5710597355e0'
down_revision: Union[str, Sequence[str], None] = '5d1366ae7a4d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """ADR-011: per-tenant, human-confirmed PHI column classification. `superseded_at` makes this
    append-only — a re-classification writes a new row and supersedes the old one rather than
    UPDATE-in-place, so `data.suggest_phi_classification`'s history is auditable. The partial
    unique index is what actually enforces "exactly one current row per column" — a constraint
    correctness itself depends on, not just a convenience index.
    """
    op.create_table(
        'phi_column_classifications',
        sa.Column('classification_id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('tenant_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('connection_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('entity_name', sa.String(length=255), nullable=False),
        sa.Column('column_name', sa.String(length=255), nullable=False),
        sa.Column('classification', sa.String(length=32), nullable=False),
        sa.Column('transform_strategy', sa.String(length=32), nullable=False),
        sa.Column('suggested_by', sa.String(length=16), nullable=False),
        sa.Column('confirmed', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('confirmed_by', sa.String(length=128), nullable=True),
        sa.Column('confirmed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('superseded_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['connection_id'], ['connections.connection_id']),
    )
    op.create_index(
        'ix_phi_column_classifications_tenant', 'phi_column_classifications', ['tenant_id']
    )
    op.create_index(
        'ix_phi_classification_current',
        'phi_column_classifications',
        ['tenant_id', 'connection_id', 'entity_name', 'column_name'],
        unique=True,
        postgresql_where=sa.text('superseded_at IS NULL'),
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON phi_column_classifications TO hiva_orchestrator_app"
    )


def downgrade() -> None:
    op.execute("REVOKE ALL ON phi_column_classifications FROM hiva_orchestrator_app")
    op.drop_index('ix_phi_classification_current', table_name='phi_column_classifications')
    op.drop_index('ix_phi_column_classifications_tenant', table_name='phi_column_classifications')
    op.drop_table('phi_column_classifications')
