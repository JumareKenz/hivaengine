"""Ensure the admin_chat schema exists.

Revision ID: 010
Revises: 009
Create Date: 2026-08-21

Every table in this alembic chain (001-009) is created with an unqualified name, relying on
whatever `search_path` the connecting role has configured — but nothing in this chain, or in
the inline bootstrap DDL this mirrors (app/core/platform_db.py), ever created the `admin_chat`
schema itself. On a fresh database with `search_path=admin_chat,public` (the shared-Postgres,
schema-per-service convention chatbot_platform already uses — see docker-compose.yml),
Postgres silently falls through to `public` for every one of these tables when the first schema
in search_path doesn't exist, which is harmless only for as long as nothing else in `public`
collides with them.

Idempotent — safe to run even if tables from 001-009 already exist in `public` from before this
fix (it does not move them; it only ensures the schema exists so *future* fresh installs land in
the right place).
"""
from alembic import op

revision = "010"
down_revision = "009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS admin_chat")


def downgrade() -> None:
    # Deliberately not DROP SCHEMA: this schema may hold real tables/data by the time anyone
    # downgrades past this revision, and a cascading drop is not a reversible operation this
    # migration should ever perform on someone else's behalf.
    pass
