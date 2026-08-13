"""create capability approvals

Revision ID: 7d6402d21e83
Revises: 086b69fafe22
Create Date: 2026-08-04 17:10:38.687869

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '7d6402d21e83'
down_revision: Union[str, Sequence[str], None] = '086b69fafe22'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """A.6: capability-API-native approval (ADR-005's own "Revisit when"). `tenant_id` stores the
    external chatbot_platform org_id verbatim (matching CapabilityContext.tenant_id's shape at
    this layer, and AuditRecord.tenant_id's identical convention) — no FK to `tenants`, since a
    bridge row may not exist yet at request time and creating one as a side effect of an approval
    record would be a surprising write.
    """
    op.create_table(
        'capability_approvals',
        sa.Column('approval_id', sa.Text(), primary_key=True),
        sa.Column('tenant_id', sa.String(length=255), nullable=False),
        sa.Column('capability_name', sa.String(length=255), nullable=False),
        sa.Column('capability_version', sa.String(length=32), nullable=False),
        sa.Column('payload', postgresql.JSONB(), nullable=False),
        sa.Column('connection_id', sa.String(length=64), nullable=True),
        sa.Column('requested_by', sa.String(length=128), nullable=True),
        sa.Column('correlation_id', sa.String(length=64), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='pending'),
        sa.Column('decided_by', sa.String(length=128), nullable=True),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('reason', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    )
    op.create_index('ix_capability_approvals_tenant', 'capability_approvals', ['tenant_id'])
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON capability_approvals TO hiva_orchestrator_app")


def downgrade() -> None:
    op.execute("REVOKE ALL ON capability_approvals FROM hiva_orchestrator_app")
    op.drop_index('ix_capability_approvals_tenant', table_name='capability_approvals')
    op.drop_table('capability_approvals')
