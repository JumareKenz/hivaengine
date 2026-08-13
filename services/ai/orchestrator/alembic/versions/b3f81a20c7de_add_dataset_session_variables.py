"""add dataset_session_variables

Named intermediate results that survive between turns. Stores the DEFINITION (a validated SELECT)
rather than a materialized copy, so a variable is recomputed from current rows on every use and
can never go stale against the dataset it describes.

Revision ID: b3f81a20c7de
Revises: a1c7e93b5f42
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b3f81a20c7de"
down_revision: Union[str, Sequence[str], None] = "a1c7e93b5f42"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "dataset_session_variables",
        sa.Column("variable_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("session_key", sa.String(length=255), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dataset_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("sql", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("variable_id"),
        # CASCADE so a saved variable can never be the reason a dataset cannot be erased — the
        # same compliance trap the semantic interpretation cache hit before its own FK was fixed.
        sa.ForeignKeyConstraint(
            ["dataset_id"], ["structured_datasets.dataset_id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("session_key", "dataset_id", "name", name="uq_session_variable"),
    )
    op.create_index(
        "ix_dataset_session_variables_session", "dataset_session_variables", ["session_key"]
    )
    op.create_index(
        "ix_dataset_session_variables_dataset", "dataset_session_variables", ["dataset_id"]
    )
    op.create_index(
        "ix_dataset_session_variables_tenant", "dataset_session_variables", ["tenant_id"]
    )
    # UPDATE included, unlike the append-only interpretation cache: redefining a variable under
    # the same name is the normal way a notebook namespace works.
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON dataset_session_variables TO hiva_orchestrator_app"
    )


def downgrade() -> None:
    op.drop_index("ix_dataset_session_variables_tenant", table_name="dataset_session_variables")
    op.drop_index("ix_dataset_session_variables_dataset", table_name="dataset_session_variables")
    op.drop_index("ix_dataset_session_variables_session", table_name="dataset_session_variables")
    op.drop_table("dataset_session_variables")
