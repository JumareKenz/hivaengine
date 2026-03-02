"""Create org DB connection tables.

Revision ID: 001_create_org_tables
Revises:     (none – initial migration)
Create Date: 2026-03-02

Tables created
──────────────
  orgs                – org registry (lightweight; auth service owns full data)
  org_db_connections  – encrypted connection credentials per org
  org_schema_cache    – cached schema snapshots (TTL-based)
  query_audit_log     – append-only hash-chained audit trail

Security notes
──────────────
  • query_audit_log has no UPDATE/DELETE grant in production.
    After running this migration, execute:
      REVOKE UPDATE, DELETE ON query_audit_log FROM hiva_app;
    and use a separate write-only role for audit inserts.

  • org_db_connections stores only ciphertext.  Plaintext credentials
    are never written to this table.
"""

from alembic import op
import sqlalchemy as sa

revision = "001_create_org_tables"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ── orgs ─────────────────────────────────────────────────────────────────
    op.execute("""
        CREATE TABLE IF NOT EXISTS orgs (
            id            TEXT         PRIMARY KEY,
            slug          VARCHAR(64)  UNIQUE,
            name          VARCHAR(255) NOT NULL DEFAULT '',
            tier          VARCHAR(32)  NOT NULL DEFAULT 'standard',
            db_conn_limit SMALLINT     NOT NULL DEFAULT 3,
            created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW()
        )
    """)

    # ── org_db_connections ────────────────────────────────────────────────────
    op.execute("""
        CREATE TABLE IF NOT EXISTS org_db_connections (
            id                      TEXT        PRIMARY KEY,
            org_id                  TEXT        NOT NULL,
            display_name            VARCHAR(255) NOT NULL,
            db_type                 VARCHAR(32)  NOT NULL,
            host_encrypted          TEXT        NOT NULL,
            port                    SMALLINT    NOT NULL,
            database_name_encrypted TEXT        NOT NULL,
            username_encrypted      TEXT        NOT NULL,
            encrypted_password      TEXT        NOT NULL,
            encryption_key_id       TEXT        NOT NULL,
            ssl_mode                VARCHAR(32) NOT NULL DEFAULT 'require',
            ssl_ca_cert_encrypted   TEXT,
            extra_options           JSONB,
            is_primary              BOOLEAN     NOT NULL DEFAULT FALSE,
            status                  VARCHAR(32) NOT NULL DEFAULT 'testing',
            last_tested_at          TIMESTAMPTZ,
            last_test_error         TEXT,
            schema_snapshot_at      TIMESTAMPTZ,
            created_by              TEXT,
            created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)

    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_org_conn_org_id
            ON org_db_connections(org_id)
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_org_conn_status
            ON org_db_connections(org_id, status)
    """)
    # One active primary per org
    op.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_org_primary_active
            ON org_db_connections(org_id)
            WHERE is_primary = TRUE AND status <> 'revoked'
    """)

    # ── org_schema_cache ──────────────────────────────────────────────────────
    op.execute("""
        CREATE TABLE IF NOT EXISTS org_schema_cache (
            id          TEXT        PRIMARY KEY,
            conn_id     TEXT        NOT NULL
                            REFERENCES org_db_connections(id) ON DELETE CASCADE,
            schema_json JSONB       NOT NULL,
            captured_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            expires_at  TIMESTAMPTZ NOT NULL
        )
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_schema_cache_conn_id
            ON org_schema_cache(conn_id)
    """)

    # ── query_audit_log (append-only) ─────────────────────────────────────────
    op.execute("""
        CREATE TABLE IF NOT EXISTS query_audit_log (
            id                  BIGSERIAL    PRIMARY KEY,
            query_id            TEXT         NOT NULL,
            org_id              TEXT         NOT NULL,
            conn_id             TEXT,
            user_id             TEXT,
            nl_query            TEXT,
            generated_sql       TEXT,
            row_count_returned  INT,
            execution_ms        INT,
            was_blocked         BOOLEAN      NOT NULL DEFAULT FALSE,
            block_reason        TEXT,
            client_ip           TEXT,
            created_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
            entry_hash          CHAR(64),
            previous_hash       CHAR(64)
        )
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_audit_org_time
            ON query_audit_log(org_id, created_at DESC)
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_audit_conn_time
            ON query_audit_log(conn_id, created_at DESC)
    """)

    # Production hardening (run manually as superuser after migration):
    # REVOKE UPDATE, DELETE ON query_audit_log FROM hiva_app;


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS query_audit_log")
    op.execute("DROP TABLE IF EXISTS org_schema_cache")
    op.execute("DROP TABLE IF EXISTS org_db_connections")
    op.execute("DROP TABLE IF EXISTS orgs")
