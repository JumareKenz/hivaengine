"""Add HIU (Hiva Intelligence Unit) ledger tables.

Revision ID: 014
Revises: 013
Create Date: 2026-08-21

hiu_balances: one row per org, the real-time balance checked/debited on every gated request
across chatbot_platform (documents/chatbots/vetting) and, over the internal HTTP API in
app/api/internal/hiu.py, admin_chat's hivalink/dhis2 surfaces too. Debited via a single
conditional UPDATE (balance >= amount) rather than a separate locking/caching layer — Postgres's
own row-level atomicity is sufficient here; see app/services/hiu_ledger.py.

hiu_transactions: append-only audit trail of every balance change, independent of
hiu_balances's current value — reconciliation should never depend on this table and
hiu_balances staying in lockstep by assumption alone, so balance_after is recorded at write time
on every row.

No backfill: every org starts at balance=0 (a row is created lazily on first debit/credit
attempt, not seeded here) — an org with no HIU balance simply cannot make a metered call until
credited, which is correct for a brand-new ledger with no prior payment history to reconstruct.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "014"
down_revision: Union[str, None] = "013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "hiu_balances",
        sa.Column("org_id", sa.String(64), primary_key=True),
        sa.Column("balance", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "hiu_transactions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", sa.String(64), nullable=False),
        sa.Column("delta", sa.Integer(), nullable=False),
        sa.Column("balance_after", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.String(255), nullable=False),
        sa.Column("scope", sa.String(50), nullable=True),
        sa.Column("reference", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_hiu_transactions_org_id", "hiu_transactions", ["org_id"])
    op.create_index("ix_hiu_transactions_org_created", "hiu_transactions", ["org_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_hiu_transactions_org_created", table_name="hiu_transactions")
    op.drop_index("ix_hiu_transactions_org_id", table_name="hiu_transactions")
    op.drop_table("hiu_transactions")
    op.drop_table("hiu_balances")
