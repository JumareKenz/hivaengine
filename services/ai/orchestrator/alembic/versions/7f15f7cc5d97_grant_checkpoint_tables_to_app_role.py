"""grant checkpoint tables to app role

Revision ID: 7f15f7cc5d97
Revises: 0b396dff3eb5
Create Date: 2026-07-29 07:16:32.916351

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7f15f7cc5d97'
down_revision: Union[str, Sequence[str], None] = '0b396dff3eb5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_CHECKPOINT_TABLES = ["checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations"]


def upgrade() -> None:
    """LangGraph's AsyncPostgresSaver.setup() (scripts/setup_checkpointer.py) creates these
    tables as the owner role, since it issues CREATE TABLE and hiva_orchestrator_app is
    deliberately never granted that. This migration must run AFTER setup_checkpointer.py, or the
    GRANTs below fail because the tables don't exist yet. hiva_orchestrator_app needs full CRUD
    here (unlike audit_events) — mid-turn checkpoints for a paused/resumed graph are transient
    working state, not an append-only audit trail, so there's no immutability guarantee to
    protect."""
    for table in _CHECKPOINT_TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO hiva_orchestrator_app")


def downgrade() -> None:
    for table in _CHECKPOINT_TABLES:
        op.execute(f"REVOKE ALL ON {table} FROM hiva_orchestrator_app")
