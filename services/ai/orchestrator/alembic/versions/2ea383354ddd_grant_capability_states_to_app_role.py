"""grant capability_states to app role

Revision ID: 2ea383354ddd
Revises: 55636a62df17
Create Date: 2026-07-31 08:10:30.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '2ea383354ddd'
down_revision: Union[str, Sequence[str], None] = '55636a62df17'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Full CRUD, unlike audit_events: toggling enabled state IS the feature, so unlike an audit
    trail there is no immutability guarantee to protect here — same reasoning as the checkpoint
    tables' grant (7f15f7cc5d97), not the audit_events one (adbc3d146b0a)."""
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON capability_states TO hiva_orchestrator_app")


def downgrade() -> None:
    op.execute("REVOKE ALL ON capability_states FROM hiva_orchestrator_app")
