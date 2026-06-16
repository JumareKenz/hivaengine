"""Add portal tables: dhis2_connections and hiva_schedules.

Revision ID: 005
Revises: 004
Create Date: 2026-05-05
"""
from alembic import op

revision = "005"
down_revision = "004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE IF NOT EXISTS dhis2_connections (
        id                  TEXT         PRIMARY KEY,
        org_id              TEXT         NOT NULL,
        display_name        VARCHAR(255) NOT NULL,
        dhis2_url           TEXT         NOT NULL,
        username_encrypted  TEXT         NOT NULL,
        password_encrypted  TEXT         NOT NULL,
        encryption_key_id   TEXT         NOT NULL,
        status              VARCHAR(32)  NOT NULL DEFAULT 'testing',
        last_tested_at      TIMESTAMPTZ,
        last_test_error     TEXT,
        server_version      TEXT,
        created_by          TEXT,
        created_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
        updated_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW()
    )
    """)
    op.execute("""
    CREATE INDEX IF NOT EXISTS idx_dhis2_conn_org ON dhis2_connections(org_id)
    """)

    op.execute("""
    CREATE TABLE IF NOT EXISTS hiva_schedules (
        id              TEXT         PRIMARY KEY,
        org_id          TEXT         NOT NULL,
        connection_id   TEXT         NOT NULL,
        connection_type VARCHAR(32)  NOT NULL DEFAULT 'dhis2',
        schedule_type   VARCHAR(32)  NOT NULL,
        hour            SMALLINT     NOT NULL,
        minute          SMALLINT     NOT NULL DEFAULT 0,
        timezone        VARCHAR(64)  NOT NULL DEFAULT 'UTC',
        report_type     VARCHAR(64)  NOT NULL DEFAULT 'summary',
        is_active       BOOLEAN      NOT NULL DEFAULT TRUE,
        last_run_at     TIMESTAMPTZ,
        last_run_error  TEXT,
        created_by      TEXT,
        created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
        updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
    )
    """)
    op.execute("""
    CREATE INDEX IF NOT EXISTS idx_hiva_sched_org ON hiva_schedules(org_id)
    """)
    op.execute("""
    CREATE INDEX IF NOT EXISTS idx_hiva_sched_active
        ON hiva_schedules(is_active) WHERE is_active = TRUE
    """)


# DHIS2 Metadata Cache Tables
    op.execute("""
    CREATE TABLE IF NOT EXISTS dhis2_indicator_cache (
        id              SERIAL       PRIMARY KEY,
        connection_id   TEXT         NOT NULL,
        uid             TEXT         NOT NULL,
        code            TEXT,
        display_name    TEXT         NOT NULL,
        short_name      TEXT,
        description     TEXT,
        numerator       TEXT,
        denominator    TEXT,
        annualized      BOOLEAN       DEFAULT FALSE,
        cached_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW()
    )
    """)
    op.execute("""
    CREATE INDEX IF NOT EXISTS idx_dhis2_indic_cache_conn 
        ON dhis2_indicator_cache(connection_id)
    """)

    op.execute("""
    CREATE TABLE IF NOT EXISTS dhis2_data_element_cache (
        id              SERIAL       PRIMARY KEY,
        connection_id   TEXT         NOT NULL,
        uid             TEXT         NOT NULL,
        code            TEXT,
        display_name    TEXT         NOT NULL,
        short_name      TEXT,
        description     TEXT,
        value_type      TEXT,
        aggregation_type TEXT,
        cached_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW()
    )
    """)
    op.execute("""
    CREATE INDEX IF NOT EXISTS idx_dhis2_de_cache_conn 
        ON dhis2_data_element_cache(connection_id)
    """)

    op.execute("""
    CREATE TABLE IF NOT EXISTS dhis2_org_unit_cache (
        id              SERIAL       PRIMARY KEY,
        connection_id   TEXT         NOT NULL,
        uid             TEXT         NOT NULL,
        code            TEXT,
        display_name    TEXT         NOT NULL,
        short_name      TEXT,
        level           INTEGER,
        parent_uid      TEXT,
        cached_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW()
    )
    """)
    op.execute("""
    CREATE INDEX IF NOT EXISTS idx_dhis2_ou_cache_conn 
        ON dhis2_org_unit_cache(connection_id)
    """)
    op.execute("""
    CREATE INDEX IF NOT EXISTS idx_dhis2_ou_cache_level 
        ON dhis2_org_unit_cache(level)
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS dhis2_org_unit_cache")
    op.execute("DROP TABLE IF EXISTS dhis2_data_element_cache")
    op.execute("DROP TABLE IF EXISTS dhis2_indicator_cache")
    op.execute("DROP TABLE IF EXISTS hiva_schedules")
    op.execute("DROP TABLE IF EXISTS dhis2_connections")
