"""Add Schema Sage knowledge-graph tables.

Revision ID: 004
Revises: 003
Create Date: 2026-03-30

Seven new tables:
  sage_semantic_mappings  – one row per table per connection
  sage_column_mappings    – one row per column per table
  sage_business_glossary  – org-specific concept/metric definitions
  sage_few_shot_examples  – NL-to-SQL pairs per connection
  sage_drift_log          – schema change history
  sage_refinement_log     – query success/failure feedback
  sage_onboarding_sessions – wizard state (resumable)
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "004"
down_revision = "003_org_rate_limits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE IF NOT EXISTS sage_semantic_mappings (
        id                  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
        connection_id       TEXT        NOT NULL,
        org_id              TEXT        NOT NULL,
        physical_table      TEXT        NOT NULL,
        logical_entity      TEXT        NOT NULL,
        description         TEXT,
        domain_tags         JSONB       NOT NULL DEFAULT '[]',
        example_questions   JSONB       NOT NULL DEFAULT '[]',
        onboarding_status   VARCHAR(32) NOT NULL DEFAULT 'auto_mapped',
        is_active           BOOLEAN     NOT NULL DEFAULT TRUE,
        created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        UNIQUE (connection_id, physical_table)
    );
    CREATE INDEX IF NOT EXISTS ix_sage_sm_org
        ON sage_semantic_mappings (org_id);
    CREATE INDEX IF NOT EXISTS ix_sage_sm_status
        ON sage_semantic_mappings (onboarding_status)
        WHERE onboarding_status <> 'wizard_complete';
    """)

    op.execute("""
    CREATE TABLE IF NOT EXISTS sage_column_mappings (
        id                  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
        mapping_id          UUID        NOT NULL REFERENCES sage_semantic_mappings(id) ON DELETE CASCADE,
        connection_id       TEXT        NOT NULL,
        org_id              TEXT        NOT NULL,
        physical_column     TEXT        NOT NULL,
        logical_name        TEXT        NOT NULL,
        business_label      TEXT        NOT NULL,
        description         TEXT,
        data_type           TEXT,
        unit                TEXT,
        is_pii              BOOLEAN     NOT NULL DEFAULT FALSE,
        is_metric           BOOLEAN     NOT NULL DEFAULT FALSE,
        confidence_score    FLOAT       NOT NULL DEFAULT 0.5,
        needs_review        BOOLEAN     NOT NULL DEFAULT FALSE,
        is_active           BOOLEAN     NOT NULL DEFAULT TRUE,
        created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        UNIQUE (connection_id, mapping_id, physical_column)
    );
    CREATE INDEX IF NOT EXISTS ix_sage_cm_conn
        ON sage_column_mappings (connection_id);
    CREATE INDEX IF NOT EXISTS ix_sage_cm_review
        ON sage_column_mappings (connection_id)
        WHERE needs_review = TRUE;
    """)

    op.execute("""
    CREATE TABLE IF NOT EXISTS sage_business_glossary (
        id                  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
        connection_id       TEXT        NOT NULL,
        org_id              TEXT        NOT NULL,
        term                TEXT        NOT NULL,
        definition          TEXT        NOT NULL,
        physical_mapping    JSONB,
        synonyms            JSONB       NOT NULL DEFAULT '[]',
        source              VARCHAR(32) NOT NULL DEFAULT 'wizard',
        created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        UNIQUE (connection_id, term)
    );
    CREATE INDEX IF NOT EXISTS ix_sage_bg_org
        ON sage_business_glossary (org_id, connection_id);
    """)

    op.execute("""
    CREATE TABLE IF NOT EXISTS sage_few_shot_examples (
        id                  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
        connection_id       TEXT        NOT NULL,
        org_id              TEXT        NOT NULL,
        question            TEXT        NOT NULL,
        sql_query           TEXT        NOT NULL,
        explanation         TEXT,
        source              VARCHAR(32) NOT NULL DEFAULT 'wizard',
        use_count           INT         NOT NULL DEFAULT 0,
        success_rate        FLOAT       NOT NULL DEFAULT 1.0,
        qdrant_point_id     TEXT,
        created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
    CREATE INDEX IF NOT EXISTS ix_sage_fse_conn
        ON sage_few_shot_examples (connection_id);
    """)

    op.execute("""
    CREATE TABLE IF NOT EXISTS sage_drift_log (
        id                  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
        connection_id       TEXT        NOT NULL,
        org_id              TEXT        NOT NULL,
        drift_type          VARCHAR(32) NOT NULL,
        affected_object     TEXT        NOT NULL,
        change_description  TEXT        NOT NULL,
        old_value           JSONB,
        new_value           JSONB,
        auto_resolved       BOOLEAN     NOT NULL DEFAULT FALSE,
        admin_notified      BOOLEAN     NOT NULL DEFAULT FALSE,
        resolved_at         TIMESTAMPTZ,
        detected_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
    CREATE INDEX IF NOT EXISTS ix_sage_dl_conn
        ON sage_drift_log (connection_id, detected_at DESC);
    """)

    op.execute("""
    CREATE TABLE IF NOT EXISTS sage_refinement_log (
        id                  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
        connection_id       TEXT        NOT NULL,
        org_id              TEXT        NOT NULL,
        mapping_ids         JSONB       NOT NULL DEFAULT '[]',
        query_id            TEXT,
        was_successful      BOOLEAN     NOT NULL,
        failure_type        VARCHAR(64),
        failure_detail      TEXT,
        recorded_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );
    CREATE INDEX IF NOT EXISTS ix_sage_rl_conn
        ON sage_refinement_log (connection_id, recorded_at DESC);
    """)

    op.execute("""
    CREATE TABLE IF NOT EXISTS sage_onboarding_sessions (
        id                  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
        connection_id       TEXT        NOT NULL UNIQUE,
        org_id              TEXT        NOT NULL,
        status              VARCHAR(32) NOT NULL DEFAULT 'in_progress',
        current_phase       VARCHAR(32) NOT NULL DEFAULT 'context_gathering',
        current_item_index  INT         NOT NULL DEFAULT 0,
        context_summary     TEXT,
        messages            JSONB       NOT NULL DEFAULT '[]',
        items_reviewed      INT         NOT NULL DEFAULT 0,
        items_total         INT         NOT NULL DEFAULT 0,
        started_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        completed_at        TIMESTAMPTZ
    );
    """)


def downgrade() -> None:
    for tbl in [
        "sage_onboarding_sessions",
        "sage_refinement_log",
        "sage_drift_log",
        "sage_few_shot_examples",
        "sage_business_glossary",
        "sage_column_mappings",
        "sage_semantic_mappings",
    ]:
        op.execute(f"DROP TABLE IF EXISTS {tbl} CASCADE")
