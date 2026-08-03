"""create activity_events table

Revision ID: 37a54e2714aa
Revises: 39be58c21ec0
Create Date: 2026-08-01 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '37a54e2714aa'
down_revision: Union[str, Sequence[str], None] = '39be58c21ec0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """The Event Bus's first real subscriber (scripts/analytics_event_consumer.py) writes here —
    one row per consumed platform event (shared/fabric/ports/events.py's PlatformEvent), fed
    entirely by the real capability.invoked/completed/failed events app/fabric/host.py already
    publishes today. `tenant_id` is the internal uuid, matching every other table's convention."""
    op.create_table(
        'activity_events',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('event_type', sa.String(length=64), nullable=False),
        sa.Column('tenant_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('capability', sa.String(length=128), nullable=True),
        sa.Column('capability_version', sa.String(length=32), nullable=True),
        sa.Column('correlation_id', sa.String(length=128), nullable=True),
        sa.Column('actor_id', sa.String(length=128), nullable=True),
        sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('received_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    )
    op.create_index('ix_activity_events_event_type', 'activity_events', ['event_type'])
    op.create_index('ix_activity_events_tenant_id', 'activity_events', ['tenant_id'])
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON activity_events TO hiva_orchestrator_app")


def downgrade() -> None:
    op.execute("REVOKE ALL ON activity_events FROM hiva_orchestrator_app")
    op.drop_index('ix_activity_events_tenant_id', table_name='activity_events')
    op.drop_index('ix_activity_events_event_type', table_name='activity_events')
    op.drop_table('activity_events')
