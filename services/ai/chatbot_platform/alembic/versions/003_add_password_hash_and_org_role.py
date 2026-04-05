"""Add password_hash and org_role to organizations.

Revision ID: 003
Revises: 002
Create Date: 2026-03-04 00:00:00.000000

password_hash: bcrypt hash of org login password (nullable — existing orgs
  cannot log in until a platform admin sets their password).
org_role: role embedded in JWT at login time (default: org_admin).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "003"
down_revision: Union[str, None] = "002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column("password_hash", sa.String(255), nullable=True),
    )
    op.add_column(
        "organizations",
        sa.Column(
            "org_role",
            sa.String(50),
            nullable=False,
            server_default="org_admin",
        ),
    )


def downgrade() -> None:
    op.drop_column("organizations", "org_role")
    op.drop_column("organizations", "password_hash")
