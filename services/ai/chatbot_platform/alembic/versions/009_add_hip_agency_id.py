"""Add hip_agency_id to organizations.

Revision ID: 009
Revises: 008
Create Date: 2026-08-01 00:00:00.000000

Maps a chatbot_platform org to the HIP MySQL claims database's `agency_id` column
(claims.agency_id / services.agency_id / drugs.agency_id). Nullable: no such mapping existed
anywhere before this migration, and most orgs in this environment aren't linked to a HIP agency.
Required by GET /api/v1/vetting/claims (app/api/v1/vetting.py) to scope claim discovery to the
requesting org instead of querying across every agency in the shared HIP database.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "009"
down_revision: Union[str, None] = "008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column("hip_agency_id", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("organizations", "hip_agency_id")
