"""add monotonic seq column to audit_events

Revision ID: 636553300db1
Revises: 7f15f7cc5d97
Create Date: 2026-07-29 08:35:00.905097

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '636553300db1'
down_revision: Union[str, Sequence[str], None] = '7f15f7cc5d97'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """checkpoint_* tables are intentionally excluded here — autogenerate flagged them for
    DROP because they belong to LangGraph's AsyncPostgresSaver (created by
    scripts/setup_checkpointer.py), not to Base.metadata; they're a different lifecycle
    entirely and must never be touched by this app's own migrations."""
    op.add_column('audit_events', sa.Column('seq', sa.BigInteger(), sa.Identity(always=True), nullable=False))
    op.create_unique_constraint('audit_events_seq_key', 'audit_events', ['seq'])


def downgrade() -> None:
    op.drop_constraint('audit_events_seq_key', 'audit_events', type_='unique')
    op.drop_column('audit_events', 'seq')
