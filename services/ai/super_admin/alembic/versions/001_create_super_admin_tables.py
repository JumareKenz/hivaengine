"""Create super admin tables.

Revision ID: 001_super_admin
Revises:     (none — independent chain from chatbot_platform migrations)
Create Date: 2026-04-17

Tables created
──────────────
  super_admins             – isolated super admin accounts
  super_admin_sessions     – refresh token registry (revocation support)
  super_admin_audit_logs   – immutable action trail (no UPDATE/DELETE in prod)
  state_deployments        – per-state feature flags + WhatsApp config
  platform_settings        – global key-value config store
  language_content         – multilingual UI string overrides
  system_alerts            – health alerts with resolve workflow
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "001_super_admin"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ── super_admins ──────────────────────────────────────────────────────────
    op.create_table(
        "super_admins",
        sa.Column("id", postgresql.UUID(), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("is_root", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("NOW()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("NOW()")),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email", name="uq_super_admins_email"),
    )
    op.create_index("ix_super_admins_email", "super_admins", ["email"])

    # ── super_admin_sessions ──────────────────────────────────────────────────
    op.create_table(
        "super_admin_sessions",
        sa.Column("id", postgresql.UUID(), nullable=False),
        sa.Column("admin_id", postgresql.UUID(), nullable=False),
        sa.Column("refresh_token_hash", sa.String(64), nullable=False),
        sa.Column("ip_address", sa.String(50), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("NOW()")),
        sa.ForeignKeyConstraint(["admin_id"], ["super_admins.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("refresh_token_hash", name="uq_session_token_hash"),
    )
    op.create_index("ix_super_admin_sessions_admin_id", "super_admin_sessions", ["admin_id"])

    # ── super_admin_audit_logs ────────────────────────────────────────────────
    op.create_table(
        "super_admin_audit_logs",
        sa.Column("id", postgresql.UUID(), nullable=False),
        sa.Column("admin_id", postgresql.UUID(), nullable=True),
        sa.Column("admin_email", sa.String(255), nullable=False),
        sa.Column("action", sa.String(100), nullable=False),
        sa.Column("resource_type", sa.String(50), nullable=False),
        sa.Column("resource_id", sa.String(255), nullable=True),
        sa.Column("request_method", sa.String(10), nullable=False),
        sa.Column("request_path", sa.String(500), nullable=False),
        sa.Column("ip_address", sa.String(50), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("old_value", postgresql.JSONB(), nullable=True),
        sa.Column("new_value", postgresql.JSONB(), nullable=True),
        sa.Column("success", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("NOW()")),
        sa.ForeignKeyConstraint(["admin_id"], ["super_admins.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_sa_audit_admin_id", "super_admin_audit_logs", ["admin_id"])
    op.create_index("ix_sa_audit_action", "super_admin_audit_logs", ["action"])
    op.create_index("ix_sa_audit_created_at", "super_admin_audit_logs", ["created_at"])

    # ── state_deployments ─────────────────────────────────────────────────────
    op.create_table(
        "state_deployments",
        sa.Column("id", postgresql.UUID(), nullable=False),
        sa.Column("state_code", sa.String(10), nullable=False),
        sa.Column("state_name", sa.String(100), nullable=False),
        sa.Column("whatsapp_number", sa.String(20), nullable=True),
        sa.Column("whatsapp_phone_number_id", sa.String(50), nullable=True),
        sa.Column("whatsapp_access_token_encrypted", sa.Text(), nullable=True),
        sa.Column("feature_voice", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("feature_triage", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("feature_nl_to_sql", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("feature_whatsapp", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("feature_clinical_pph", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("enabled_languages", postgresql.ARRAY(sa.String(10)), nullable=False,
                  server_default=sa.text("ARRAY['en']")),
        sa.Column("extra_config", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("NOW()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("NOW()")),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("state_code", name="uq_state_deployments_code"),
    )
    op.create_index("ix_state_deployments_code", "state_deployments", ["state_code"])

    # ── platform_settings ─────────────────────────────────────────────────────
    op.create_table(
        "platform_settings",
        sa.Column("id", postgresql.UUID(), nullable=False),
        sa.Column("key", sa.String(200), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("value_type", sa.String(20), nullable=False, server_default="string"),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("updated_by_id", postgresql.UUID(), nullable=True),
        sa.Column("updated_by_email", sa.String(255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("NOW()")),
        sa.ForeignKeyConstraint(["updated_by_id"], ["super_admins.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key", name="uq_platform_settings_key"),
    )
    op.create_index("ix_platform_settings_key", "platform_settings", ["key"])

    # ── language_content ──────────────────────────────────────────────────────
    op.create_table(
        "language_content",
        sa.Column("id", postgresql.UUID(), nullable=False),
        sa.Column("lang_code", sa.String(10), nullable=False),
        sa.Column("string_key", sa.String(200), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("context", sa.Text(), nullable=True),
        sa.Column("updated_by_id", postgresql.UUID(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("NOW()")),
        sa.ForeignKeyConstraint(["updated_by_id"], ["super_admins.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("lang_code", "string_key", name="uq_lang_key"),
    )
    op.create_index("ix_language_content_lang_code", "language_content", ["lang_code"])

    # ── system_alerts ─────────────────────────────────────────────────────────
    op.create_table(
        "system_alerts",
        sa.Column("id", postgresql.UUID(), nullable=False),
        sa.Column("severity", sa.String(20), nullable=False),
        sa.Column("service", sa.String(50), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=True),
        sa.Column("is_resolved", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by_id", postgresql.UUID(), nullable=True),
        sa.Column("resolved_by_email", sa.String(255), nullable=True),
        sa.Column("created_by_id", postgresql.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("NOW()")),
        sa.ForeignKeyConstraint(["resolved_by_id"], ["super_admins.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_id"], ["super_admins.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_system_alerts_severity", "system_alerts", ["severity"])
    op.create_index("ix_system_alerts_service", "system_alerts", ["service"])
    op.create_index("ix_system_alerts_is_resolved", "system_alerts", ["is_resolved"])
    op.create_index("ix_system_alerts_created_at", "system_alerts", ["created_at"])


def downgrade() -> None:
    op.drop_table("system_alerts")
    op.drop_table("language_content")
    op.drop_table("platform_settings")
    op.drop_table("state_deployments")
    op.drop_table("super_admin_audit_logs")
    op.drop_table("super_admin_sessions")
    op.drop_table("super_admins")
