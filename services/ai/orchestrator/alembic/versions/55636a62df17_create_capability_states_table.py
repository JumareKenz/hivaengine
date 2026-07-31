"""create capability_states table

Revision ID: 55636a62df17
Revises: 636553300db1
Create Date: 2026-07-31 08:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '55636a62df17'
down_revision: Union[str, Sequence[str], None] = '636553300db1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """No tenant_id column, deliberately: this table is platform-wide by design (an operator
    disabling a capability disables it for every tenant). Grants are a separate migration —
    see the paired 'grant capability_states to app role' revision immediately after this one."""
    op.create_table(
        'capability_states',
        sa.Column('state_id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('capability_name', sa.String(length=128), nullable=False),
        sa.Column('capability_version', sa.String(length=32), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('updated_by', sa.String(length=128), nullable=False),
        sa.Column('reason', sa.Text(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint('capability_name', 'capability_version', name='uq_capability_states_name_version'),
    )
    op.create_index('ix_capability_states_capability_name', 'capability_states', ['capability_name'])


def downgrade() -> None:
    op.drop_index('ix_capability_states_capability_name', table_name='capability_states')
    op.drop_table('capability_states')
