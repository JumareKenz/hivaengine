"""Add product scope + chatbot restriction to api_keys.

Revision ID: 013
Revises: 012
Create Date: 2026-08-21 00:00:00.000000

Adds the two columns a partner-embeddable, per-product API key needs:
  - scope: nullable text array. NULL means unrestricted (every key issued before this
    migration keeps authenticating against all three surfaces — chatbots, documents,
    vetting — exactly as before). A non-null value restricts the key to only the listed
    surfaces; enforced in app/core/security.py's require_scoped_org.
  - chatbot_id: nullable FK to chatbots.id, further restricting a "chatbots"/"documents"
    scoped key to one specific chatbot (a partner embedding one org's HivaDox corpus or
    Hiva Assistant instance, not every chatbot the org runs). Not meaningful for a
    "vetting"-only key, so left unenforced there.

No backfill needed: both columns default to NULL (unrestricted), which is exactly the
existing behavior for every key already issued.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "013"
down_revision: Union[str, None] = "012"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "api_keys",
        sa.Column("scope", postgresql.ARRAY(sa.String()), nullable=True),
    )
    op.add_column(
        "api_keys",
        sa.Column(
            "chatbot_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chatbots.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.create_index("ix_api_keys_chatbot_id", "api_keys", ["chatbot_id"])


def downgrade() -> None:
    op.drop_index("ix_api_keys_chatbot_id", table_name="api_keys")
    op.drop_column("api_keys", "chatbot_id")
    op.drop_column("api_keys", "scope")
