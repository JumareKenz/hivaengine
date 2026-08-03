"""create memories table

Revision ID: 39be58c21ec0
Revises: 36a52b466432
Create Date: 2026-08-01 17:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '39be58c21ec0'
down_revision: Union[str, Sequence[str], None] = '36a52b466432'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """The Memory Layer's first (Postgres) backend — app/memory/postgres_store.py. `tenant_id` is
    the internal uuid, matching `artifacts.tenant_id`'s own convention (every graph-facing caller
    still only ever sees the external org id — MemoryStore's public interface resolves it).
    Grants included in the same migration (unlike capability_states' historical split) since this
    table is mutable by the app role from day one, not an afterthought."""
    op.create_table(
        'memories',
        sa.Column('memory_id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('tenant_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('user_id', sa.String(length=128), nullable=True),
        sa.Column('kind', sa.String(length=64), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        # Named "refs", not "references" — REFERENCES is a reserved SQL keyword (foreign-key
        # syntax); using it as a bare column name breaks every unquoted SQL statement against it.
        sa.Column('refs', postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default='{}'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    )
    op.create_index('ix_memories_tenant_id', 'memories', ['tenant_id'])
    op.create_index('ix_memories_kind', 'memories', ['kind'])
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON memories TO hiva_orchestrator_app")


def downgrade() -> None:
    op.execute("REVOKE ALL ON memories FROM hiva_orchestrator_app")
    op.drop_index('ix_memories_kind', table_name='memories')
    op.drop_index('ix_memories_tenant_id', table_name='memories')
    op.drop_table('memories')
