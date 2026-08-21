"""Add users table for per-person accounts within an org (Hivadox Phase 0).

Revision ID: 012
Revises: 011
Create Date: 2026-08-05 00:00:00.000000

Before this, Organization itself was the login (one email/password/org_role per org). This
migration adds real per-person accounts underneath an org, plus a seat cap
(Organization.max_users, mirroring the existing max_chatbots pattern).

Backfills one User row (role=org_admin, is_active=True) per existing Organization that already has
a password_hash set, copying contact_email/password_hash/org_role — so current logins keep working
once app/api/v1/agency.py's auth moves from Organization to User. Organization.password_hash/
org_role are left in place (deprecated, unused going forward) rather than dropped — no destructive
change against live data.

Also fixes a real, pre-existing schema-drift bug found while building this: the live
`organizations` table has NO primary key constraint on `id` at all (confirmed via
`pg_constraint` — the SQLAlchemy model declares `primary_key=True`, but the actual DDL that
created this table, at some point in this service's migration history, never enforced it). This
silently worked until now because nothing had ever tried to add a real foreign key referencing
`organizations.id` — Postgres requires the referenced column to have a unique/PK constraint, and
`CREATE TABLE users (... FOREIGN KEY(org_id) REFERENCES organizations(id) ...)` fails outright
without one. 95/95 rows confirmed to already have distinct, non-null `id` values, so adding the
constraint is safe against live data. Fixed here rather than worked around, since a table with no
enforced uniqueness on its identity column is a real latent data-integrity risk independent of this
feature.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "012"
down_revision: Union[str, None] = "011"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Pre-existing schema drift, fixed here — see module docstring. Required before the users
    # table's FK on org_id can be created at all.
    op.create_primary_key("pk_organizations", "organizations", ["id"])

    op.add_column(
        "organizations",
        sa.Column("max_users", sa.Integer(), nullable=False, server_default="10"),
    )

    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("email", sa.String(255), nullable=False, unique=True),
        sa.Column("display_name", sa.String(255), nullable=False, server_default=""),
        sa.Column("password_hash", sa.String(255), nullable=True),
        sa.Column("role", sa.String(50), nullable=False, server_default="org_viewer"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("invited_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("invite_token_hash", sa.String(64), nullable=True),
        sa.Column("invite_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_users_org_id", "users", ["org_id"])
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.create_index("ix_users_invite_token_hash", "users", ["invite_token_hash"])

    # Backfill: one org_admin User per existing Organization with a password already set.
    op.execute(
        """
        INSERT INTO users (id, org_id, email, display_name, password_hash, role, is_active, accepted_at, created_at, updated_at)
        SELECT gen_random_uuid(), id, contact_email, name, password_hash, 'org_admin', true, now(), now(), now()
        FROM organizations
        WHERE password_hash IS NOT NULL
        """
    )


def downgrade() -> None:
    op.drop_index("ix_users_invite_token_hash", table_name="users")
    op.drop_index("ix_users_email", table_name="users")
    op.drop_index("ix_users_org_id", table_name="users")
    op.drop_table("users")
    op.drop_column("organizations", "max_users")
    op.drop_constraint("pk_organizations", "organizations", type_="primary")
