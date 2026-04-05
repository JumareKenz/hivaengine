"""Add agent_mode to chatbots table.

Revision ID: 004
Revises: 003
Create Date: 2026-03-28 00:00:00.000000

agent_mode controls per-chatbot agentic routing:
  auto          — automatic clinical intent detection (default)
  force_agentic — always activate agentic engine regardless of query
  force_passive — always use standard RAG, bypass agentic engine
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "004"
down_revision: Union[str, None] = "003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "chatbots",
        sa.Column(
            "agent_mode",
            sa.String(20),
            nullable=False,
            server_default="auto",
        ),
    )


def downgrade() -> None:
    op.drop_column("chatbots", "agent_mode")
