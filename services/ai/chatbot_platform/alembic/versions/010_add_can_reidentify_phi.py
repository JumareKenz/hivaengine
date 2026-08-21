"""Add can_reidentify_phi flag to organizations.

Revision ID: 010
Revises: 009
Create Date: 2026-08-04 00:00:00.000000

Grants an org's issued JWTs the "phi_reidentify" role (in addition to org_role) — a narrower grant
than org_admin, letting a platform admin authorize an org to call the orchestrator's
data.reidentify capability without also granting every other org_admin-only action. Defaults to
false so no org is granted this until a platform admin flips it (same convention as
007_add_is_public_facing.py). See docs/platform/adr/ADR-011-phi-deidentification-choke-point.md.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "010"
down_revision: Union[str, None] = "009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column(
            "can_reidentify_phi",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("organizations", "can_reidentify_phi")
