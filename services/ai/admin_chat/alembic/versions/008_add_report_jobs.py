"""Add report_jobs and report_runs tables for HIVA Agent scheduler.

Revision ID: 008
Revises: 007
Create Date: 2026-06-16
"""
from alembic import op

revision = "008"
down_revision = "007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Report Jobs table
    op.execute("""
    CREATE TABLE IF NOT EXISTS report_jobs (
        id                      TEXT         PRIMARY KEY DEFAULT gen_random_uuid()::TEXT,
        user_id                 VARCHAR(255) NOT NULL,
        org_id                  TEXT         NOT NULL,
        connection_id           TEXT         NOT NULL,
        name                    VARCHAR(255) NOT NULL,
        description             TEXT,
        status                  VARCHAR(20)  NOT NULL DEFAULT 'draft',
        schedule_cron           VARCHAR(100) NOT NULL,
        schedule_label          VARCHAR(255) NOT NULL,
        output_format           VARCHAR(10)  NOT NULL DEFAULT 'pdf',
        report_config           JSONB        NOT NULL DEFAULT '{}',
        notification_channels   JSONB        NOT NULL DEFAULT '[]',
        recipients              JSONB        NOT NULL DEFAULT '[]',
        last_run_at             TIMESTAMPTZ,
        last_run_status         VARCHAR(20),
        next_run_at             TIMESTAMPTZ,
        created_at              TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
        updated_at              TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
        CONSTRAINT valid_status CHECK (status IN ('draft', 'active', 'paused')),
        CONSTRAINT valid_output_format CHECK (output_format IN ('pdf', 'excel')),
        CONSTRAINT valid_last_run_status CHECK (last_run_status IS NULL OR last_run_status IN ('success', 'failed', 'running'))
    )
    """)

    op.execute("""
    CREATE INDEX IF NOT EXISTS idx_report_jobs_user_status
        ON report_jobs(user_id, status)
    """)

    op.execute("""
    CREATE INDEX IF NOT EXISTS idx_report_jobs_org
        ON report_jobs(org_id)
    """)

    op.execute("""
    CREATE INDEX IF NOT EXISTS idx_report_jobs_active_next_run
        ON report_jobs(status, next_run_at)
        WHERE status = 'active'
    """)

    # Report Runs table (execution history)
    op.execute("""
    CREATE TABLE IF NOT EXISTS report_runs (
        id                  TEXT         PRIMARY KEY DEFAULT gen_random_uuid()::TEXT,
        job_id              TEXT         NOT NULL REFERENCES report_jobs(id) ON DELETE CASCADE,
        status              VARCHAR(20)  NOT NULL DEFAULT 'queued',
        started_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
        completed_at        TIMESTAMPTZ,
        duration_ms         INTEGER,
        error_message       TEXT,
        output_file_path    VARCHAR(500),
        output_file_url     VARCHAR(500),
        created_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
        CONSTRAINT valid_run_status CHECK (status IN ('queued', 'running', 'success', 'failed'))
    )
    """)

    op.execute("""
    CREATE INDEX IF NOT EXISTS idx_report_runs_job_created
        ON report_runs(job_id, created_at DESC)
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS report_runs")
    op.execute("DROP TABLE IF EXISTS report_jobs")
