"""
Phase B structured-data ingestion (migration d208db7f92e3). Three tables: `StructuredDataset` (one
row per uploaded file), `StructuredDatasetColumn` (its PHI-classified schema, reusing ADR-011's
taxonomy), `StructuredDatasetRow` (the actual data, JSONB, already de-identified at write time —
see hiva_structured_ingestion's capabilities for why).
"""

import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy import DateTime

from app.core.database import Base


class StructuredDataset(Base):
    __tablename__ = "structured_datasets"

    dataset_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    display_name: Mapped[str] = mapped_column(String(255))
    source_filename: Mapped[str] = mapped_column(String(500))
    file_hash: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="pending_confirmation")
    row_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[str] = mapped_column(String(128))
    # Machine-suggested via app/core/report_classification.py — e.g. "epic_signal_physician_efficiency",
    # "finance", "hr_staffing", "patient_satisfaction", "clinical_kpis", or "other" (honest fallback,
    # never a forced guess). Nullable: not populated until classification actually runs.
    report_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Uploader-supplied or inferred from a detected date column's min/max (Phase 4 trend
    # analysis) — see migration 0f773d7675db's docstring. Both nullable: not every dataset has an
    # identifiable reporting period.
    reporting_period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reporting_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Explicit, uploader-asserted "this replaces/extends that" link — never inferred.
    supersedes_dataset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("structured_datasets.dataset_id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Machine-suggested via app/core/report_classification.py::suggest_dataset_vocabulary — names
    # which column (if any) is this dataset's org-unit-level dimension ("Department" for Epic
    # Signal-shaped data, "Ward" for DHIS2-shaped data). The human-readable label itself is NOT
    # stored here a second time — read that column's own `semantic_label` instead. Nullable: not
    # every dataset has an identifiable org-unit dimension.
    org_unit_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Asynchronous ingestion (migration <async_upload_migration>): classify/transform/persist runs
    # in a background task after the initiating request returns with status="ingesting", so the
    # non-blocking best-effort findings a synchronous upload used to return inline (duplicate hash,
    # invalid dates, categorical near-matches — app/api/v2/data_uploads.py's UploadWarnings) have
    # nowhere else to live for a later `GET /uploads/{id}` to surface once processing finishes.
    # Nullable: absent while status="ingesting", and for any dataset uploaded before this migration.
    warnings: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Set (alongside status="failed") when the background ingestion task raises — an upload must
    # never be left silently stuck at status="ingesting" forever with no visible reason, whether it
    # failed from bad data mid-processing or the worker process restarted mid-task (see the
    # startup sweep in app/main.py's lifespan). Nullable: absent for every dataset that isn't failed.
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Long-format detection (migration <long_format_metrics>) — machine-suggested via
    # report_classification.py::suggest_dataset_vocabulary, re-validated against real PHI
    # classification the same way org_unit_column is. Set together or not at all: a dataset where
    # one row = one (entity, metric) pair, e.g. Epic Signal's "Metric"/"Value" columns, rather than
    # one column per metric. When set, the dashboard's "metrics" are the DISTINCT VALUES of
    # `metric_name_column` (e.g. "Time in In Basket per Day"), each read from the shared
    # `metric_value_column` — not one metric per numeric column, which is meaningless here (it
    # would blend every different measurement's numbers into one incomparable pool). Nullable: most
    # uploads are the normal one-column-per-metric shape and have neither.
    metric_name_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    metric_value_column: Mapped[str | None] = mapped_column(String(255), nullable=True)


class StructuredDatasetColumn(Base):
    __tablename__ = "structured_dataset_columns"

    dataset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("structured_datasets.dataset_id"), primary_key=True
    )
    column_name: Mapped[str] = mapped_column(String(255), primary_key=True)
    inferred_type: Mapped[str] = mapped_column(String(32))
    classification: Mapped[str] = mapped_column(String(32))
    transform_strategy: Mapped[str] = mapped_column(String(32))
    # Machine-suggested human-readable meaning ("Provider Name", "Documentation Time") — orthogonal
    # to `classification` above (a PHI risk category), see migration 059c0cba1432's docstring.
    semantic_label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Machine-suggested unit of measurement ("minutes", "%", "NGN") for a numeric column — see
    # migration e9f613513caa. Nullable: only meaningful for numeric columns, and only populated
    # when confidently inferable (never a guessed default).
    unit: Mapped[str | None] = mapped_column(String(64), nullable=True)


class StructuredDatasetRow(Base):
    __tablename__ = "structured_dataset_rows"

    dataset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("structured_datasets.dataset_id"), primary_key=True
    )
    row_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    row_data: Mapped[dict] = mapped_column(JSONB)
