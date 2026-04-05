"""Add agent tracking columns to messages table.

Revision ID: 006
Revises: 005
Create Date: 2026-04-05 00:00:00.000000

These columns store the agent engine's per-turn output so that clinical
reasoning state (phase, confidence, danger signs, protocol) is persisted
alongside each assistant message.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "006"
down_revision: Union[str, None] = "005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("agent_phase", sa.String(30), nullable=True))
    op.add_column("messages", sa.Column("agent_confidence", sa.Integer, nullable=True))
    op.add_column("messages", sa.Column("danger_signs_json", sa.Text, nullable=True))
    op.add_column("messages", sa.Column("protocol_cited", sa.Text, nullable=True))
    op.add_column("messages", sa.Column("is_clinical", sa.Boolean, nullable=True))
    op.add_column("messages", sa.Column("agent_mode", sa.String(20), nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "agent_mode")
    op.drop_column("messages", "is_clinical")
    op.drop_column("messages", "protocol_cited")
    op.drop_column("messages", "danger_signs_json")
    op.drop_column("messages", "agent_confidence")
    op.drop_column("messages", "agent_phase")
