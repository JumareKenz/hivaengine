"""add execution_trace to messages

Revision ID: 36a52b466432
Revises: 2ea383354ddd
Create Date: 2026-08-01 15:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '36a52b466432'
down_revision: Union[str, Sequence[str], None] = '2ea383354ddd'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """One more JSONB column on `messages`, same shape as the existing reasoning_trace/tool_calls
    columns — the structured per-turn execution trace (app/graph/nodes/trace.py). No grant needed:
    `messages` already has a table-level GRANT (adbc3d146b0a), which covers new columns."""
    op.add_column('messages', sa.Column('execution_trace', postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.drop_column('messages', 'execution_trace')
