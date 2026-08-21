"""Add product scope to org_api_keys.

Revision ID: 009
Revises: 008
Create Date: 2026-08-21

Adds the column a partner-embeddable, per-product API key needs: scope, a nullable text
array. NULL means unrestricted (every key created before this migration keeps authenticating
against every product surface, exactly as before). A non-null value restricts the key to the
listed surfaces ("hivalink" — /api/v1/agency/* and /api/v2/platform/*; "dhis2" —
/api/v1/portal/*'s DHIS2-specific routes), enforced in app/api/v1/agency/auth.py's
require_org_member_scoped/require_org_admin_scoped and app/api/v2/routes.py's
require_platform_api_key.

No backfill needed: the column defaults to NULL (unrestricted), which is exactly the existing
behavior for every key already issued.
"""
from alembic import op

revision = "009"
down_revision = "008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    ALTER TABLE org_api_keys ADD COLUMN IF NOT EXISTS scope TEXT[]
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE org_api_keys DROP COLUMN IF EXISTS scope")
