"""grant least-privilege role, no update/delete on audit_events

Revision ID: adbc3d146b0a
Revises: e0b62ee987ad
Create Date: 2026-07-29 02:49:50.327585

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'adbc3d146b0a'
down_revision: Union[str, Sequence[str], None] = 'e0b62ee987ad'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_MUTABLE_TABLES = ["tenants", "conversations", "messages", "artifacts", "connections"]


def upgrade() -> None:
    """The app's runtime connection (hiva_orchestrator_app) is a different role than the one
    that owns these tables (whatever ran the migrations) — that's what makes this REVOKE mean
    something. In Postgres, a table's OWNER always bypasses GRANT/REVOKE, so restricting the
    same role that owns the tables would be a no-op; the app must connect as a distinct,
    lesser-privileged role for the audit_events append-only guarantee to be real. Mirrors
    admin_chat's query_audit_log migration (001_create_org_tables.py)."""
    for table in _MUTABLE_TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO hiva_orchestrator_app")
    op.execute("GRANT SELECT, INSERT ON audit_events TO hiva_orchestrator_app")
    op.execute("REVOKE UPDATE, DELETE ON audit_events FROM hiva_orchestrator_app")


def downgrade() -> None:
    op.execute("REVOKE ALL ON audit_events FROM hiva_orchestrator_app")
    for table in _MUTABLE_TABLES:
        op.execute(f"REVOKE ALL ON {table} FROM hiva_orchestrator_app")
