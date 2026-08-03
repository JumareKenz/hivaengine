"""create workspaces, rename conversations.project_id to workspace_id, scope memories/artifacts

Revision ID: 5d1366ae7a4d
Revises: 37a54e2714aa
Create Date: 2026-08-01 19:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '5d1366ae7a4d'
down_revision: Union[str, Sequence[str], None] = '37a54e2714aa'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Workspace Context (app/models/workspace.py). `conversations.project_id` has existed since
    the very first schema migration (e0b62ee987ad) but was never once populated by any code path
    in this codebase — safe to rename with no data migration, not a new parallel column."""
    op.create_table(
        'workspaces',
        sa.Column('workspace_id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('tenant_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('created_by', sa.String(length=128), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    )
    op.create_index('ix_workspaces_tenant_id', 'workspaces', ['tenant_id'])
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON workspaces TO hiva_orchestrator_app")

    op.alter_column('conversations', 'project_id', new_column_name='workspace_id')
    op.create_foreign_key(
        'fk_conversations_workspace_id', 'conversations', 'workspaces', ['workspace_id'], ['workspace_id']
    )

    op.add_column('memories', sa.Column('workspace_id', postgresql.UUID(as_uuid=True), nullable=True))
    op.create_index('ix_memories_workspace_id', 'memories', ['workspace_id'])
    op.create_foreign_key(
        'fk_memories_workspace_id', 'memories', 'workspaces', ['workspace_id'], ['workspace_id']
    )

    op.add_column('artifacts', sa.Column('workspace_id', postgresql.UUID(as_uuid=True), nullable=True))
    op.create_index('ix_artifacts_workspace_id', 'artifacts', ['workspace_id'])
    op.create_foreign_key(
        'fk_artifacts_workspace_id', 'artifacts', 'workspaces', ['workspace_id'], ['workspace_id']
    )


def downgrade() -> None:
    op.drop_constraint('fk_artifacts_workspace_id', 'artifacts', type_='foreignkey')
    op.drop_index('ix_artifacts_workspace_id', table_name='artifacts')
    op.drop_column('artifacts', 'workspace_id')

    op.drop_constraint('fk_memories_workspace_id', 'memories', type_='foreignkey')
    op.drop_index('ix_memories_workspace_id', table_name='memories')
    op.drop_column('memories', 'workspace_id')

    op.drop_constraint('fk_conversations_workspace_id', 'conversations', type_='foreignkey')
    op.alter_column('conversations', 'workspace_id', new_column_name='project_id')

    op.execute("REVOKE ALL ON workspaces FROM hiva_orchestrator_app")
    op.drop_index('ix_workspaces_tenant_id', table_name='workspaces')
    op.drop_table('workspaces')
