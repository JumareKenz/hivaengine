"""Add is_public_facing flag to organizations.

Revision ID: 007
Revises: 006
Create Date: 2026-04-24 00:00:00.000000

Gates whether an organization is exposed via the public /api/public/ask gateway.
Defaults to false so no tenant is exposed until a platform admin flips the flag.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "007"
down_revision: Union[str, None] = "006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column(
            "is_public_facing",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.create_index(
        "ix_organizations_is_public_facing",
        "organizations",
        ["is_public_facing"],
    )


def downgrade() -> None:
    op.drop_index("ix_organizations_is_public_facing", table_name="organizations")
    op.drop_column("organizations", "is_public_facing")
