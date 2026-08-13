"""create phi tenant keys and token vault

Revision ID: 086b69fafe22
Revises: 5710597355e0
Create Date: 2026-08-04 16:34:06.516696

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '086b69fafe22'
down_revision: Union[str, Sequence[str], None] = '5710597355e0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """ADR-011's reversible-pseudonymization storage. Two tables, deliberately separate:
    `phi_tenant_keys` holds one wrapped DEK + one wrapped HMAC key per tenant (never the same key
    used for both AEAD and HMAC purposes); `phi_token_vault` holds the actual reversible payloads,
    looked up by a deterministic HMAC hash rather than by plaintext, so the same value always
    tokenizes to the same token within a tenant+column without ever indexing on the raw value
    itself.
    """
    op.create_table(
        'phi_tenant_keys',
        sa.Column('tenant_id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('wrapped_dek', sa.Text(), nullable=False),
        sa.Column('hmac_lookup_key_wrapped', sa.Text(), nullable=False),
        sa.Column('key_version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('rotated_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON phi_tenant_keys TO hiva_orchestrator_app")

    op.create_table(
        'phi_token_vault',
        sa.Column('token', sa.Text(), primary_key=True),
        sa.Column('tenant_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('column_key', sa.String(length=400), nullable=False),
        sa.Column('value_lookup_hash', sa.Text(), nullable=False),
        sa.Column('encrypted_value', sa.Text(), nullable=False),
        sa.Column('dek_key_version', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['tenant_id'], ['phi_tenant_keys.tenant_id']),
    )
    op.create_index(
        'ix_phi_token_vault_lookup',
        'phi_token_vault',
        ['tenant_id', 'column_key', 'value_lookup_hash'],
        unique=True,
    )
    op.create_index('ix_phi_token_vault_tenant', 'phi_token_vault', ['tenant_id'])
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON phi_token_vault TO hiva_orchestrator_app")


def downgrade() -> None:
    op.execute("REVOKE ALL ON phi_token_vault FROM hiva_orchestrator_app")
    op.drop_index('ix_phi_token_vault_tenant', table_name='phi_token_vault')
    op.drop_index('ix_phi_token_vault_lookup', table_name='phi_token_vault')
    op.drop_table('phi_token_vault')

    op.execute("REVOKE ALL ON phi_tenant_keys FROM hiva_orchestrator_app")
    op.drop_table('phi_tenant_keys')
