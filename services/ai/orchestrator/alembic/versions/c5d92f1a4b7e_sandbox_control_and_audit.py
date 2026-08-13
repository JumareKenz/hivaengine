"""sandbox kill switch and execution audit

Two operational requirements for running generated SQL against production data: the ability to
stop it instantly without a deploy, and a record of every attempt.

Revision ID: c5d92f1a4b7e
Revises: b3f81a20c7de
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c5d92f1a4b7e"
down_revision: Union[str, Sequence[str], None] = "b3f81a20c7de"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Kill switch. A row, not an environment variable: several workers serve requests and a
    # restart is a deploy. Flipping this row stops sandbox execution everywhere within the cache
    # TTL, with no code change and no downtime.
    op.create_table(
        "sandbox_control",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_by", sa.String(length=128), nullable=False, server_default="system"),
        sa.CheckConstraint("id = 1", name="ck_sandbox_control_singleton"),
    )
    op.execute("INSERT INTO sandbox_control (id, enabled, reason) VALUES (1, true, 'initial')")

    # Audit. Records who asked, against what, what was generated, and what happened — including
    # rejections, which are the security-relevant events. Deliberately stores the STATEMENT and
    # never the RESULT: the statement is the security decision, the result is the tenant's data.
    op.create_table(
        "sandbox_executions",
        sa.Column("execution_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=True, index=True),
        sa.Column("session_key", sa.String(length=255), nullable=True),
        sa.Column("dataset_id", postgresql.UUID(as_uuid=True), nullable=True, index=True),
        sa.Column("statement", sa.Text(), nullable=False, server_default=""),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("rows_returned", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("isolation", sa.String(length=32), nullable=False, server_default="unknown"),
    )
    op.create_index("ix_sandbox_executions_at", "sandbox_executions", ["at"])
    op.create_index("ix_sandbox_executions_outcome", "sandbox_executions", ["outcome"])

    op.execute("GRANT SELECT, UPDATE ON sandbox_control TO hiva_orchestrator_app")
    # INSERT only — an audit row the application can edit or delete is not an audit row.
    op.execute("GRANT SELECT, INSERT ON sandbox_executions TO hiva_orchestrator_app")


def downgrade() -> None:
    op.drop_index("ix_sandbox_executions_outcome", table_name="sandbox_executions")
    op.drop_index("ix_sandbox_executions_at", table_name="sandbox_executions")
    op.drop_table("sandbox_executions")
    op.drop_table("sandbox_control")
