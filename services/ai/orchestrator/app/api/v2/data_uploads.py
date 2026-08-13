"""
`POST /api/v2/data/uploads` — Phase B structured-data ingestion, extended for Hivadox's Upload
Manager (Phase 1): CSV, XLSX, and XML (see `app/core/xlsx_ingestion.py`/`xml_ingestion.py` for the
parsers and their scope/limits), plus report-type detection, semantic column labeling, and real
validation (content-hash duplicate detection, real date parsing, categorical-value normalization
suggestions — see `app/core/report_classification.py`/`data_validation.py`).

**Asynchronous since 2026-08-09 — read this before touching either endpoint below.** Parsing and
PHI classification are local/fast and independent of row count, so they still happen inline: `POST
/uploads` returns as soon as the file is parsed and its columns classified, with `status=
"ingesting"` and real `columns` already populated. Everything that scales with row count or makes an
LLM call (row transform + persist, duplicate/date/categorical validation, report-type/semantic-label/
vocabulary suggestion) runs in a background task (`_finish_upload_ingestion`) started via
`asyncio.create_task` — no job queue exists in this codebase, so this is deliberately the simplest
thing that removes the HTTP-timeout ceiling entirely, not a promise of durability across a process
restart (see the startup sweep in `app/main.py`'s `lifespan`, and `sweep_orphaned_ingestions` below,
for what happens to a dataset whose background task died with the process). A caller polls `GET
/uploads/{dataset_id}` until `status` is `"ready"` or `"failed"` (with `error` set).

**Why this had to change, precisely (not just "large files are slow"):** the PHI vault database
this service pseudonymizes identifying columns against is on a separate, remote host — a real,
measured ~94ms round trip even on a warm connection. `pseudonymize()` was called once per cell, and
for a genuinely new value did 4 sequential round trips — for a real ~150k-row/3-identifying-column
upload, that's on the order of 600k round trips, which cannot complete inside any HTTP timeout
regardless of the timeout's length. Two independent fixes were needed, not one: `pseudonymize_batch()`
(`app/core/phi_token_service.py`) cuts that to a small constant per column, independent of row count;
moving ingestion to a background task removes the timeout ceiling entirely for whatever cost remains
(including for a future file large enough that even the batched cost adds up).

This is still a single-pass pipeline (upload → parse → classify → transform → persist), not a
two-phase "preview, let a human correct classifications, then confirm" flow — this platform has no
object-storage layer to hold raw file bytes between two separate HTTP requests, and backgrounding
the work doesn't change that; it only decouples *when the client is told the result* from *how long
the pipeline takes*. Correcting a PHI classification after the fact IS supported, but only in one
direction — see `app/fabric/structured_dataset_correction.py`.

Report-type and semantic-column-label detection are best-effort and machine-suggested, never
silently authoritative — a low-confidence or failed classification degrades to an honest fallback
("other" / the column's own name), not a guess presented as fact. Validation warnings (duplicate
upload, invalid dates, categorical near-matches) are surfaced, never silently acted on — nothing is
auto-corrected or blocked on a suggestion alone.

**One disclosed, narrow loosening of `app/core/phi_taxonomy.py`'s universal fail-closed default,
scoped only to this pipeline:** a column that matched no identifying hint (UNCLASSIFIED) and whose
inferred type is numeric is stored PASSTHROUGH instead of pseudonymized — see the comment at this
override's call site for the full reasoning, and ADR-011's 2026-08-07 update for why this widens,
not introduces, the small-cell disclosure risk that already existed for the pre-existing
cost/count/quantity NON_IDENTIFYING allowlist.
"""

import asyncio
import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import get_current_user
from app.core.config import settings
from app.core.csv_ingestion import CsvParseError, infer_column_types, parse_csv
from app.core.data_validation import (
    compute_content_hash,
    find_duplicate_dataset,
    suggest_categorical_normalizations,
    validate_dates,
)
from app.core.database import async_session, get_db
from app.core.dataset_queries import (
    get_tenant_dataset,
    list_dataset_columns,
    list_distinct_column_values,
    list_tenant_datasets,
)
from app.core.graph_state import UserContext
from app.core.period_inference import infer_reporting_period
from app.core.phi_key_manager import get_or_create_tenant_keys
from app.core.phi_taxonomy import PhiClassification, TransformStrategy, is_safe_grouping_column, suggest_column_policy
from app.core.phi_token_service import pseudonymize_batch
from app.core.phi_transform_apply import apply_column_transform
from app.core.phi_vault_database import phi_vault_session
from app.core.report_classification import (
    suggest_dataset_vocabulary,
    suggest_metric_value_column,
    suggest_report_type,
    suggest_semantic_labels,
)
from app.core.xlsx_ingestion import XlsxParseError, parse_xlsx
from app.core.xml_ingestion import XmlParseError, parse_xml
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow
from app.repositories.tenant_repo import TenantRepository

logger = logging.getLogger("hiva.api.data_uploads")

router = APIRouter(prefix="/api/v2/data", tags=["data-uploads"])

# asyncio.create_task() returns a Task that is only weakly referenced by the event loop — with
# nothing else holding a strong reference, it can be garbage-collected mid-run (a well-known
# asyncio footgun: https://docs.python.org/3/library/asyncio-task.html#asyncio.create_task). Every
# background ingestion task is kept here until it finishes, discarded via its own done-callback.
_background_ingestion_tasks: set[asyncio.Task] = set()


def _run_in_background(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _background_ingestion_tasks.add(task)
    task.add_done_callback(_background_ingestion_tasks.discard)
    return task

_SAMPLE_ROWS_IN_RESPONSE = 5

_PARSERS = {
    "csv": (parse_csv, CsvParseError),
    "xlsx": (parse_xlsx, XlsxParseError),
    "xml": (parse_xml, XmlParseError),
}


def _select_parser(filename: str | None):
    ext = (filename or "").rsplit(".", 1)[-1].lower() if filename and "." in filename else ""
    if ext not in _PARSERS:
        if ext == "xls":
            raise HTTPException(
                status_code=422,
                detail="Legacy .xls (binary Excel) is not supported — please re-save as .xlsx.",
            )
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported file type '.{ext}'. Supported: .csv, .xlsx, .xml",
        )
    return _PARSERS[ext]


class ColumnOut(BaseModel):
    column_name: str
    inferred_type: str
    classification: str
    transform_strategy: str
    semantic_label: str


class MetricVocabulary(BaseModel):
    display_name: str
    unit: str | None = None


class DatasetVocabulary(BaseModel):
    """The Hivadox dashboard's `src` schema object — describes this dataset's own vocabulary
    (metric display names/units, the org-unit-level label) so a frontend never hardcodes source
    vocabulary. See app/core/report_classification.py::suggest_dataset_vocabulary for how
    org_unit_column/units are machine-suggested at upload time; display names reuse the
    already-existing per-column `semantic_label` rather than duplicating it under a new name."""

    org_unit_column: str | None
    org_unit_level_label: str | None
    metrics: dict[str, MetricVocabulary]
    metric_name_column: str | None = None
    """Set only for a long-format dataset (StructuredDataset.metric_name_column) — the real column
    whose DISTINCT VALUES are the keys of `metrics` above (e.g. "Time in In Basket per Day"),
    instead of `metrics` being keyed by column name. None for the normal one-column-per-metric
    shape, which is most uploads."""
    metrics_truncated: bool = False
    """Real bug found live (M&E field-test simulation, 2026-08-09): a long-format dataset with more
    distinct metric names than list_distinct_column_values' safety ceiling used to have the excess
    silently dropped from `metrics` with no indication anything was missing. True when that ceiling
    was actually hit (list_distinct_column_values' own real COUNT(DISTINCT ...) comparison, not an
    approximation) — always False for the normal one-column-per-metric shape, where `metrics` is
    never row-derived and so can never be truncated this way."""


def build_dataset_vocabulary(
    org_unit_column: str | None,
    columns: list[dict],
    *,
    metric_name_column: str | None = None,
    metric_value_column: str | None = None,
    metric_names: list[str] | None = None,
    metrics_truncated: bool = False,
) -> DatasetVocabulary:
    """`columns`: one dict per column with keys column_name/inferred_type/semantic_label/unit —
    shared shape so the upload response, GET .../schema, and the dashboard (app/api/v2/dashboard.py)
    can all build the identical object from their different sources (in-memory suggestions vs.
    persisted StructuredDatasetColumn rows) without drifting on what a DatasetVocabulary contains.
    Public (no leading underscore): used across router modules, not just within this file.

    Long-format mode: pass `metric_name_column`/`metric_value_column` (StructuredDataset's own
    fields) AND `metric_names` (the caller's own row-derived enumeration — this function has no row
    access, only column metadata, so it cannot discover these itself) together to build `metrics`
    keyed by metric NAME instead of by numeric column. Any one of the three missing falls back to
    the normal one-column-per-metric shape — an incomplete long-format signal is treated as "not
    long-format" rather than guessed at. `metrics_truncated` is the caller's own
    list_distinct_column_values() truncation result, threaded through unchanged — this function has
    no row access to compute it itself.
    """
    by_name = {c["column_name"]: c for c in columns}
    org_unit_level_label = (
        by_name[org_unit_column]["semantic_label"] if org_unit_column and org_unit_column in by_name else None
    )
    long_format = bool(metric_name_column and metric_value_column and metric_names is not None)
    if long_format:
        value_unit = by_name.get(metric_value_column, {}).get("unit")
        metrics = {name: MetricVocabulary(display_name=name, unit=value_unit) for name in metric_names}
    else:
        metrics = {
            c["column_name"]: MetricVocabulary(display_name=c["semantic_label"] or c["column_name"], unit=c.get("unit"))
            for c in columns
            if c["inferred_type"] in ("integer", "float")
        }
    return DatasetVocabulary(
        org_unit_column=org_unit_column,
        org_unit_level_label=org_unit_level_label,
        metrics=metrics,
        metric_name_column=metric_name_column if long_format else None,
        metrics_truncated=metrics_truncated if long_format else False,
    )


class UploadWarnings(BaseModel):
    duplicate_of_dataset_id: str | None = None
    date_issues: dict[str, list[dict]] = {}
    categorical_suggestions: dict[str, dict[str, str]] = {}
    unrecognized_columns: list[str] = []
    """Columns whose names matched nothing in `phi_taxonomy`'s hint tables and so fell to the
    fail-closed UNCLASSIFIED/PSEUDONYMIZE default — their real values are gone, replaced by
    `phi_tok_...`.

    Fail-closed is the right default and is not changing. What was wrong is that it was SILENT.
    Found live (2026-08-12) on a real 205k-row DHIS2 export: `Data Element`, `Org Unit` and
    `Period` all fell through, so the metric names and the reporting month were tokenized and the
    dataset was left with one unlabelled integer column — and the upload returned `status=ready`
    with nothing at all to indicate that every dimension had just been destroyed.

    The uploader is the one person who can tell whether an unrecognized column is safe, and
    `data.correct_upload_classification` already exists for them to say so. They cannot use it if
    nobody tells them there is something to correct."""


class UploadDatasetOut(BaseModel):
    dataset_id: str
    display_name: str
    status: str
    """`"ingesting"` | `"ready"` | `"failed"`. `POST /uploads` always returns `"ingesting"`;
    `GET /uploads/{id}` reflects the background task's actual current status — poll it until this
    is `"ready"` or `"failed"`."""
    error: str | None = None
    """Set only when `status == "failed"` — why the background task didn't finish."""
    row_count: int
    report_type: str | None = None
    reporting_period_start: datetime | None = None
    reporting_period_end: datetime | None = None
    reporting_period_inferred: bool = False
    supersedes_dataset_id: str | None = None
    columns: list[ColumnOut]
    """Real and complete even while `status == "ingesting"` — classification is local/fast and
    always finishes before this response is built, regardless of row count."""
    sample_rows: list[dict] = []
    """Empty while `status == "ingesting"` — rows aren't transformed/persisted yet."""
    warnings: UploadWarnings = UploadWarnings()
    """Empty while `status == "ingesting"` — duplicate/date/categorical checks run in the
    background and are persisted for `GET /uploads/{id}` to surface once `status == "ready"`."""
    src: DatasetVocabulary | None = None
    """`None` while `status == "ingesting"` — org-unit dimension and metric units are
    LLM-suggested in the background, not known at parse/classify time."""


def _parse_iso_datetime(value: str, field_name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{field_name} is not a valid ISO 8601 datetime: {value!r}")
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


@router.post("/uploads", response_model=UploadDatasetOut, status_code=202)
async def upload_tabular_dataset(
    file: UploadFile = File(...),
    display_name: str = Form(...),
    reporting_period_start: str | None = Form(None, description="ISO 8601 date/datetime — overrides inference from a detected date column."),
    reporting_period_end: str | None = Form(None, description="ISO 8601 date/datetime — overrides inference from a detected date column."),
    supersedes_dataset_id: str | None = Form(None, description="Marks this upload as replacing/extending a prior dataset (must belong to this tenant)."),
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UploadDatasetOut:
    """Parses and classifies synchronously (fast, row-count-independent), persists the dataset
    metadata + column schema, then hands transform/persist/validation/LLM-suggestion off to a
    background task and returns immediately with `status="ingesting"`. See this module's docstring
    for why — poll `GET /uploads/{dataset_id}` for completion."""
    if "org_admin" not in user.roles:
        raise HTTPException(status_code=403, detail="Only an org_admin may upload structured data.")

    # This codebase's own convention tests route functions by calling them directly (see
    # test_workflow_api.py's docstring), bypassing FastAPI's request-resolution machinery — an
    # optional Form(...) param a direct caller doesn't pass keeps its raw FieldInfo sentinel as
    # its Python-level default, not the `None` it wraps. Normalize defensively so both a real
    # request and a direct call behave identically.
    reporting_period_start = reporting_period_start if isinstance(reporting_period_start, str) else None
    reporting_period_end = reporting_period_end if isinstance(reporting_period_end, str) else None
    supersedes_dataset_id = supersedes_dataset_id if isinstance(supersedes_dataset_id, str) else None

    parse, parse_error_cls = _select_parser(file.filename)

    max_bytes = settings.MAX_TABULAR_UPLOAD_SIZE_MB * 1024 * 1024
    raw = await file.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds the {settings.MAX_TABULAR_UPLOAD_SIZE_MB}MB upload limit.",
        )

    try:
        columns, rows = parse(raw)
    except parse_error_cls as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    # Classification is local and independent of row count — safe (and better UX) to do inline so
    # the immediate response already has real `columns`, not an empty placeholder.
    inferred_types = infer_column_types(columns, rows)
    policies = {column: suggest_column_policy(column) for column in columns}
    # Narrow, disclosed loosening of the fail-closed UNCLASSIFIED default (ADR-011's 2026-08-07
    # update has the full reasoning and the small-cell-disclosure cross-reference) — scoped ONLY to
    # this upload pipeline, never touching suggest_column_policy itself (PhiRedactingConnector's
    # live-connector enforcement must stay universally fail-closed). A column that matched no
    # identifying hint at all AND whose inferred type is numeric is treated as a measurement, not an
    # identifier: NON_IDENTIFYING/PASSTHROUGH instead of PSEUDONYMIZE. Deliberately keyed off
    # `classification is UNCLASSIFIED`, not "is numeric" alone — a numeric column that already
    # resolved to a real classification (e.g. "age" -> QUASI_IDENTIFIER/GENERALIZE_AGE) reached that
    # via a real, positive hint match and must never be overridden here; this only ever touches the
    # honest "we don't know what this is" case, not a confirmed finding.
    for column in columns:
        classification, strategy = policies[column]
        if classification is PhiClassification.UNCLASSIFIED and inferred_types[column] in ("integer", "float"):
            policies[column] = (PhiClassification.NON_IDENTIFYING, TransformStrategy.PASSTHROUGH)

    tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(
        user.tenant_id, display_name=user.display_name
    )
    content_hash = compute_content_hash(raw)

    # Reporting period: uploader-supplied wins outright (both must be given together — a partial
    # override is ambiguous); otherwise inferred from a detected date column's min/max. Local/fast
    # either way, so resolved inline rather than deferred to the background task.
    period_inferred = False
    if reporting_period_start and reporting_period_end:
        period_start = _parse_iso_datetime(reporting_period_start, "reporting_period_start")
        period_end = _parse_iso_datetime(reporting_period_end, "reporting_period_end")
    elif reporting_period_start or reporting_period_end:
        raise HTTPException(
            status_code=422,
            detail="reporting_period_start and reporting_period_end must be supplied together.",
        )
    else:
        period_start, period_end = infer_reporting_period(columns, rows, inferred_types)
        period_inferred = period_start is not None

    # supersedes_dataset_id is never inferred — only an explicit, uploader-asserted link, and only
    # ever within the caller's own tenant (same cross-tenant-existence-hiding convention as
    # structured_dataset_correction.py: identical error whether missing or belongs to another tenant).
    # Validated inline (fast, O(1)) so a bad id is rejected synchronously, not discovered by polling.
    supersedes_uuid: uuid.UUID | None = None
    if supersedes_dataset_id:
        try:
            supersedes_uuid = uuid.UUID(supersedes_dataset_id)
        except ValueError:
            raise HTTPException(status_code=422, detail=f"{supersedes_dataset_id!r} is not a valid dataset id.")
        prior = await db.get(StructuredDataset, supersedes_uuid)
        if prior is None or prior.tenant_id != tenant.tenant_id:
            raise HTTPException(status_code=422, detail=f"Dataset {supersedes_dataset_id!r} does not exist.")

    dataset = StructuredDataset(
        tenant_id=tenant.tenant_id,
        display_name=display_name,
        source_filename=file.filename or "upload",
        file_hash=content_hash,
        status="ingesting",
        row_count=len(rows),
        created_by=user.user_id,
        reporting_period_start=period_start,
        reporting_period_end=period_end,
        supersedes_dataset_id=supersedes_uuid,
    )
    db.add(dataset)
    await db.flush()

    for column in columns:
        classification, strategy = policies[column]
        db.add(
            StructuredDatasetColumn(
                dataset_id=dataset.dataset_id,
                column_name=column,
                inferred_type=inferred_types[column],
                classification=classification.value,
                transform_strategy=strategy.value,
                semantic_label=column,  # placeholder — the background task's LLM suggestion replaces this
            )
        )
    await db.commit()

    _run_in_background(
        _finish_upload_ingestion(
            dataset_id=dataset.dataset_id,
            tenant_id=tenant.tenant_id,
            columns=columns,
            rows=rows,
            inferred_types=inferred_types,
            policies=policies,
            content_hash=content_hash,
        )
    )

    return UploadDatasetOut(
        dataset_id=str(dataset.dataset_id),
        display_name=dataset.display_name,
        status=dataset.status,
        row_count=dataset.row_count,
        reporting_period_start=dataset.reporting_period_start,
        reporting_period_end=dataset.reporting_period_end,
        reporting_period_inferred=period_inferred,
        supersedes_dataset_id=str(supersedes_uuid) if supersedes_uuid else None,
        columns=[
            ColumnOut(
                column_name=c,
                inferred_type=inferred_types[c],
                classification=policies[c][0].value,
                transform_strategy=policies[c][1].value,
                semantic_label=c,
            )
            for c in columns
        ],
    )


async def _finish_upload_ingestion(
    *,
    dataset_id: uuid.UUID,
    tenant_id: uuid.UUID,
    columns: list[str],
    rows: list[dict],
    inferred_types: dict[str, str],
    policies: dict[str, tuple[PhiClassification, TransformStrategy]],
    content_hash: str,
) -> None:
    """Runs detached from the request that scheduled it (`_run_in_background`) — everything here
    either scales with row count or makes an LLM call, which is exactly why it isn't inline in
    `upload_tabular_dataset` above. Owns its own DB session (the request's `db` is closed the
    moment the endpoint returns) and must leave `structured_datasets.status` in a terminal state
    (`"ready"` or `"failed"`) no matter what — a dataset stuck at `"ingesting"` forever, with no
    visible reason, is the exact failure mode this whole redesign exists to prevent.
    """
    try:
        redact_columns = frozenset(
            column for column, (_, strategy) in policies.items() if strategy is not TransformStrategy.PASSTHROUGH
        )

        async with async_session() as db:
            duplicate = await find_duplicate_dataset(db, tenant_id, content_hash)
            date_issues = validate_dates(columns, rows, inferred_types)
            categorical_suggestions = await suggest_categorical_normalizations(db, tenant_id, columns, rows)
            report_type = await suggest_report_type(columns, rows, redact_columns)
            semantic_labels = await suggest_semantic_labels(columns, rows, redact_columns)
            suggested_org_unit_column, units, suggested_metric_name_column = await suggest_dataset_vocabulary(
                columns, rows, inferred_types, redact_columns
            )
            # Re-validate against the column's REAL classification, not just its name —
            # suggest_dataset_vocabulary only ever sees column names, never the PHI decision. An
            # LLM suggesting e.g. a provider-name column as the org-unit dimension (unlikely, but
            # never trusted on say-so alone) is silently dropped to None, the same "honest fallback
            # over a guess" posture as every other machine suggestion in this pipeline.
            org_unit_column = (
                suggested_org_unit_column
                if suggested_org_unit_column and is_safe_grouping_column(*policies[suggested_org_unit_column])
                else None
            )
            # Same re-validation for the long-format metric-name dimension — grouping/displaying by
            # its values needs the exact same safety bar as org_unit_column, plus it must genuinely
            # be a name/label column (string), not a numeric one the LLM mismapped. The value column
            # is deterministic, not LLM-suggested (suggest_metric_value_column), but still needs the
            # same "confirmed safe to surface openly" check — a passthrough numeric column.
            metric_name_column = (
                suggested_metric_name_column
                if suggested_metric_name_column
                and inferred_types.get(suggested_metric_name_column) == "string"
                and is_safe_grouping_column(*policies[suggested_metric_name_column])
                else None
            )
            metric_value_column = None
            if metric_name_column:
                candidate = suggest_metric_value_column(columns, inferred_types)
                if candidate and policies[candidate][1] is TransformStrategy.PASSTHROUGH:
                    metric_value_column = candidate

            columns_by_name = {
                c.column_name: c
                for c in (
                    await db.execute(
                        select(StructuredDatasetColumn).where(StructuredDatasetColumn.dataset_id == dataset_id)
                    )
                ).scalars()
            }
            for column in columns:
                columns_by_name[column].semantic_label = semantic_labels.get(column, column)
                columns_by_name[column].unit = units.get(column)

            # PSEUDONYMIZE columns are resolved a whole column at a time, BEFORE the per-row loop
            # below — pseudonymize_batch() does a small, constant number of round trips to the
            # (remote, ~94ms/call) PHI vault database per column, independent of row count, instead
            # of pseudonymize()'s 1-to-4 round trips PER CELL. Row count alone made a real
            # ~150k-row/3-identifying-column upload effectively never complete even after fetching
            # the tenant's key once (see phi_key_manager.py) — this is what actually removes the
            # scaling, not just the per-value connection overhead.
            pseudonymize_columns = [c for c in columns if policies[c][1] is TransformStrategy.PSEUDONYMIZE]
            token_maps: dict[str, dict[str, str]] = {}
            if pseudonymize_columns:
                async with phi_vault_session() as vault_session:
                    cached_keys = await get_or_create_tenant_keys(vault_session, tenant_id)
                    try:
                        for column in pseudonymize_columns:
                            token_maps[column] = await pseudonymize_batch(
                                vault_session,
                                tenant_id,
                                f"{dataset_id}:{column}",
                                (row.get(column, "") for row in rows),
                                keys=cached_keys,
                            )
                    finally:
                        cached_keys.zero()

            for index, row in enumerate(rows):
                transformed: dict = {}
                for column in columns:
                    _, strategy = policies[column]
                    raw_value = row.get(column, "")
                    if strategy is TransformStrategy.PSEUDONYMIZE:
                        transformed[column] = token_maps[column].get(raw_value, raw_value)
                    else:
                        transformed[column] = await apply_column_transform(
                            tenant_id, dataset_id, column, raw_value, strategy
                        )
                db.add(StructuredDatasetRow(dataset_id=dataset_id, row_index=index, row_data=transformed))

            dataset = await db.get(StructuredDataset, dataset_id)
            dataset.report_type = report_type
            dataset.org_unit_column = org_unit_column
            dataset.metric_name_column = metric_name_column
            dataset.metric_value_column = metric_value_column
            dataset.warnings = UploadWarnings(
                duplicate_of_dataset_id=str(duplicate.dataset_id) if duplicate else None,
                date_issues=date_issues,
                categorical_suggestions=categorical_suggestions,
                unrecognized_columns=sorted(
                    name for name, (classification, _) in policies.items()
                    if classification is PhiClassification.UNCLASSIFIED
                ),
            ).model_dump()
            dataset.status = "ready"
            await db.commit()
    except Exception as exc:  # noqa: BLE001 — must never leave the dataset silently stuck "ingesting"
        logger.exception("Background ingestion failed for dataset %s", dataset_id)
        async with async_session() as db:
            dataset = await db.get(StructuredDataset, dataset_id)
            if dataset is not None:
                dataset.status = "failed"
                dataset.error_message = str(exc)[:2000]
                await db.commit()


async def sweep_orphaned_ingestions() -> int:
    """Called once at startup (`app/main.py`'s `lifespan`) — a dataset left at `status="ingesting"`
    from a PREVIOUS process lifetime can only mean the worker restarted mid-task, since background
    ingestion is in-process `asyncio.create_task` with no durable queue behind it (see this module's
    docstring for why that's an accepted tradeoff, not an oversight). Left alone, such a dataset
    would be stuck "ingesting" forever with nothing left running to ever finish it — the exact
    silent-hang failure mode `_finish_upload_ingestion`'s own except-clause exists to prevent for
    an in-process failure; this is that same guarantee for an out-of-process one. Returns the count
    swept, for a startup log line.
    """
    async with async_session() as db:
        stuck = (
            await db.execute(select(StructuredDataset).where(StructuredDataset.status == "ingesting"))
        ).scalars().all()
        for dataset in stuck:
            dataset.status = "failed"
            dataset.error_message = (
                "Ingestion was interrupted by a service restart before it finished. Re-upload this file."
            )
        if stuck:
            await db.commit()
        return len(stuck)


@router.get("/uploads/{dataset_id}", response_model=UploadDatasetOut)
async def get_tabular_dataset(
    dataset_id: str,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UploadDatasetOut:
    """Poll this after `POST /uploads` returns `status="ingesting"` — reflects the background
    task's actual current status. Any authenticated org member may read, same access level as
    `GET /uploads`/`GET /uploads/{id}/schema`."""
    tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(
        user.tenant_id, display_name=user.display_name
    )
    try:
        dataset_uuid = uuid.UUID(dataset_id)
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{dataset_id!r} is not a valid dataset id.")

    dataset = await get_tenant_dataset(db, tenant.tenant_id, dataset_uuid)
    if dataset is None:
        raise HTTPException(status_code=404, detail=f"Dataset {dataset_id!r} does not exist.")

    columns = await list_dataset_columns(db, dataset_uuid)
    columns_out = [
        ColumnOut(
            column_name=c.column_name,
            inferred_type=c.inferred_type,
            classification=c.classification,
            transform_strategy=c.transform_strategy,
            semantic_label=c.semantic_label or c.column_name,
        )
        for c in columns
    ]

    sample_rows: list[dict] = []
    src: DatasetVocabulary | None = None
    if dataset.status == "ready":
        sample_row_objs = (
            await db.execute(
                select(StructuredDatasetRow)
                .where(StructuredDatasetRow.dataset_id == dataset_uuid)
                .order_by(StructuredDatasetRow.row_index)
                .limit(_SAMPLE_ROWS_IN_RESPONSE)
            )
        ).scalars().all()
        sample_rows = [r.row_data for r in sample_row_objs]
        metric_names, metrics_truncated = (
            await list_distinct_column_values(db, dataset_uuid, dataset.metric_name_column)
            if dataset.metric_name_column
            else (None, False)
        )
        src = build_dataset_vocabulary(
            dataset.org_unit_column,
            [
                {
                    "column_name": c.column_name,
                    "inferred_type": c.inferred_type,
                    "semantic_label": c.semantic_label or c.column_name,
                    "unit": c.unit,
                }
                for c in columns
            ],
            metric_name_column=dataset.metric_name_column,
            metric_value_column=dataset.metric_value_column,
            metric_names=metric_names,
            metrics_truncated=metrics_truncated,
        )

    return UploadDatasetOut(
        dataset_id=str(dataset.dataset_id),
        display_name=dataset.display_name,
        status=dataset.status,
        error=dataset.error_message,
        row_count=dataset.row_count or 0,
        report_type=dataset.report_type,
        reporting_period_start=dataset.reporting_period_start,
        reporting_period_end=dataset.reporting_period_end,
        reporting_period_inferred=False,
        supersedes_dataset_id=str(dataset.supersedes_dataset_id) if dataset.supersedes_dataset_id else None,
        columns=columns_out,
        sample_rows=sample_rows,
        warnings=UploadWarnings(**dataset.warnings) if dataset.warnings else UploadWarnings(),
        src=src,
    )


class DatasetSummaryOut(BaseModel):
    dataset_id: str
    display_name: str
    source_filename: str
    status: str
    row_count: int | None
    report_type: str | None
    reporting_period_start: datetime | None
    reporting_period_end: datetime | None
    supersedes_dataset_id: str | None
    created_at: datetime
    # The uploader's `sub` claim (a chatbot_platform user id), not a display name — this service
    # never receives the acting user's own name or email (the JWT carries only `org_name`, see
    # app/core/auth.py's claims-shape docstring; `UserContext.display_name` is the *org's* name).
    # Resolving this id to a human name is chatbot_platform's job, since it owns the Users table —
    # same "orchestrator emits an opaque reference, the identity-owning service resolves it"
    # split already used for provider-identifier tokens. Not a new disclosure: `actor_id` on
    # GET /api/v2/analytics/activity already returns this same kind of bare user id unredacted.
    created_by: str


@router.get("/uploads", response_model=list[DatasetSummaryOut])
async def list_tabular_datasets(
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[DatasetSummaryOut]:
    """Backs Hivadox's unified Upload Manager (chatbot_platform's `GET /agency/uploads` calls
    this, forwarding the caller's own bearer token — the same RS256 JWT chatbot_platform issues
    verifies directly against this service's shared public key, no separate service credential
    needed). Any authenticated org member may list; only org_admin may upload."""
    tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(
        user.tenant_id, display_name=user.display_name
    )
    datasets = await list_tenant_datasets(db, tenant.tenant_id)
    return [
        DatasetSummaryOut(
            dataset_id=str(d.dataset_id),
            display_name=d.display_name,
            source_filename=d.source_filename,
            status=d.status,
            row_count=d.row_count,
            report_type=d.report_type,
            reporting_period_start=d.reporting_period_start,
            reporting_period_end=d.reporting_period_end,
            supersedes_dataset_id=str(d.supersedes_dataset_id) if d.supersedes_dataset_id else None,
            created_at=d.created_at,
            created_by=d.created_by,
        )
        for d in datasets
    ]


class DatasetSchemaOut(BaseModel):
    dataset_id: str
    src: DatasetVocabulary


@router.get("/uploads/{dataset_id}/schema", response_model=DatasetSchemaOut)
async def get_dataset_schema(
    dataset_id: str,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> DatasetSchemaOut:
    """The `src` schema object on its own, without re-fetching a whole dataset's columns/sample
    rows — lets the dashboard/report endpoints (app/api/v2/dashboard.py) reference a dataset's
    vocabulary independently of the upload response. Any authenticated org member may read this,
    same access level as GET /uploads."""
    tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(
        user.tenant_id, display_name=user.display_name
    )
    try:
        dataset_uuid = uuid.UUID(dataset_id)
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{dataset_id!r} is not a valid dataset id.")

    dataset = await get_tenant_dataset(db, tenant.tenant_id, dataset_uuid)
    if dataset is None:
        raise HTTPException(status_code=404, detail=f"Dataset {dataset_id!r} does not exist.")

    columns = await list_dataset_columns(db, dataset_uuid)
    metric_names, metrics_truncated = (
        await list_distinct_column_values(db, dataset_uuid, dataset.metric_name_column)
        if dataset.metric_name_column
        else (None, False)
    )
    vocabulary = build_dataset_vocabulary(
        dataset.org_unit_column,
        [
            {
                "column_name": c.column_name,
                "inferred_type": c.inferred_type,
                "semantic_label": c.semantic_label or c.column_name,
                "unit": c.unit,
            }
            for c in columns
        ],
        metric_name_column=dataset.metric_name_column,
        metric_value_column=dataset.metric_value_column,
        metric_names=metric_names,
        metrics_truncated=metrics_truncated,
    )
    return DatasetSchemaOut(dataset_id=str(dataset.dataset_id), src=vocabulary)
