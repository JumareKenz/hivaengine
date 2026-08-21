"""Add index on conversations.external_user_id.

Revision ID: 011
Revises: 010
Create Date: 2026-08-05 00:00:00.000000

Supports the new GDPR Art. 17 / NDPA right-to-erasure endpoint
(DELETE /chatbots/{chatbot_id}/conversations/erase), which looks up conversations by
external_user_id — previously unindexed, meaning that lookup was a full table scan. See
docs/platform/adr/ADR-013-right-to-erasure.md.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "011"
down_revision: Union[str, None] = "010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_conversations_external_user_id",
        "conversations",
        ["external_user_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_conversations_external_user_id", table_name="conversations")
