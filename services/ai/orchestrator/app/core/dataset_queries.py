"""
Shared `structured_datasets` query helpers — used by both the raw HTTP list endpoint
(`app/api/v2/data_uploads.py::list_tabular_datasets`) and the `data.list_uploads` capability
(`app/fabric/insight.py`), so the two surfaces can never drift on what "a tenant's datasets" means.

Also backs the Hivadox dashboard (`app/api/v2/dashboard.py`) and the `src`-schema GET endpoint
(`app/api/v2/data_uploads.py::get_dataset_schema`) — same reasoning, one place decides what "the
active dataset for this tenant" and "this dataset's columns" mean.
"""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow


async def list_tenant_datasets(session: AsyncSession, tenant_id: uuid.UUID) -> list[StructuredDataset]:
    result = await session.execute(
        select(StructuredDataset)
        .where(StructuredDataset.tenant_id == tenant_id)
        .order_by(StructuredDataset.created_at.desc())
    )
    return list(result.scalars().all())


async def get_tenant_dataset(
    session: AsyncSession, tenant_id: uuid.UUID, dataset_id: uuid.UUID
) -> StructuredDataset | None:
    """Deliberately worded identically (None either way) whether the dataset doesn't exist or
    belongs to another tenant — same cross-tenant-existence-hiding convention used throughout this
    service's PHI-adjacent code (structured_dataset_correction.py, phi_resolve_provider_names.py)."""
    dataset = await session.get(StructuredDataset, dataset_id)
    if dataset is None or dataset.tenant_id != tenant_id:
        return None
    return dataset


async def get_most_recent_ready_dataset(session: AsyncSession, tenant_id: uuid.UUID) -> StructuredDataset | None:
    """The dashboard's default "active dataset" when the caller doesn't name one explicitly.
    Restricted to status == "ready" — an still-ingesting or failed dataset has no rows worth
    aggregating over (or none at all)."""
    result = await session.execute(
        select(StructuredDataset)
        .where(StructuredDataset.tenant_id == tenant_id, StructuredDataset.status == "ready")
        .order_by(StructuredDataset.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def list_dataset_columns(session: AsyncSession, dataset_id: uuid.UUID) -> list[StructuredDatasetColumn]:
    result = await session.execute(
        select(StructuredDatasetColumn).where(StructuredDatasetColumn.dataset_id == dataset_id)
    )
    return list(result.scalars().all())


async def sample_dataset_rows(
    session: AsyncSession, dataset_id: uuid.UUID, limit: int
) -> tuple[list[dict], int]:
    """Up to `limit` rows spread evenly across the dataset, plus its true total row count.

    Replaces "the first `limit` rows" for every caller that reasons about a dataset it cannot read
    in full. Real defect found live (2026-08-10, analyst field test): the first 200 rows of a
    151,244-row Epic Signal upload contained TWO of its 1,146 clinicians, because a long-format
    export is written entity by entity. Asked what high performers do differently, what the most
    counterintuitive relationship was, and who the most interesting outlier was, the system
    answered each from those two people — fluently, specifically, and with no sign that its
    "dataset-wide" findings described 0.17% of the population. One answer even declared the
    dataset contained no information about high performers at all, which was true of the sample
    and false of the dataset.

    A stride keeps this deterministic (the same question twice gives the same rows, which a
    caveated answer needs) and cheap (an index-ordered scan, no sort of 151k rows), while
    guaranteeing the sample spans the whole file rather than its opening.
    """
    total = (
        await session.execute(
            select(func.count())
            .select_from(StructuredDatasetRow)
            .where(StructuredDatasetRow.dataset_id == dataset_id)
        )
    ).scalar_one()
    if total <= limit:
        return await list_dataset_row_data(session, dataset_id, limit), total

    stride = total // limit
    result = await session.execute(
        select(StructuredDatasetRow.row_data)
        .where(
            StructuredDatasetRow.dataset_id == dataset_id,
            StructuredDatasetRow.row_index % stride == 0,
        )
        .order_by(StructuredDatasetRow.row_index)
        .limit(limit)
    )
    return [row_data for (row_data,) in result.all()], total


async def count_distinct_column_values(
    session: AsyncSession, dataset_id: uuid.UUID, column_name: str
) -> int:
    """Real `COUNT(DISTINCT)` over every row — how many distinct values a column truly has, without
    fetching any of them. Cheap enough to run alongside a sampled answer, which is the point: the
    sample's coverage is meaningless without the population it is a sample of."""
    return (
        await session.execute(
            select(func.count(func.distinct(StructuredDatasetRow.row_data[column_name].astext)))
            .where(StructuredDatasetRow.dataset_id == dataset_id)
        )
    ).scalar_one()


def sample_entity_coverage(
    rows: list[dict], entity_column: str | None
) -> int | None:
    """How many distinct entities a sample actually covers — `None` when the dataset names none.

    The number that makes a sample caveat meaningful. "200 of 151,244 rows" sounds like a modest
    limitation; "covering 2 of 1,146 clinicians" tells the reader the answer is about two people.
    """
    if not entity_column:
        return None
    return len({r.get(entity_column) for r in rows if r.get(entity_column) is not None})


async def list_dataset_row_data(session: AsyncSession, dataset_id: uuid.UUID, limit: int) -> list[dict]:
    """Already-tokenized JSONB row_data only — never the ORM row objects, since every dashboard
    aggregation function in app/core/dashboard_analytics.py operates on plain dicts. `limit` is the
    caller's job to set (app/api/v2/dashboard.py uses dashboard_analytics.MAX_ROWS_PER_DATASET) —
    this helper doesn't own that policy, only the query shape."""
    result = await session.execute(
        select(StructuredDatasetRow.row_data)
        .where(StructuredDatasetRow.dataset_id == dataset_id)
        .order_by(StructuredDatasetRow.row_index)
        .limit(limit)
    )
    return [row_data for (row_data,) in result.all()]


DEFAULT_DISTINCT_VALUES_LIMIT = 2000
"""Real bug found live (M&E field-test simulation, 2026-08-09): this function's original 200-value
limit was set from a guess ("Epic Signal-shaped files report on the order of dozens to ~150
distinct metrics") that a REAL upload immediately disproved — 385 distinct metrics, silently
truncated to 200 with no indication anything was cut off. Raised well above any observed real
count as a genuine safety ceiling (defense-in-depth against a column misdetected as a bounded
metric-name dimension when it's actually near-unique-per-row), not a re-guessed "right" number —
`list_distinct_column_values` now also reports whether it truncated, so a caller can disclose it
rather than silently drop data again if a future dataset ever does exceed this."""


async def list_distinct_column_values(
    session: AsyncSession, dataset_id: uuid.UUID, column_name: str, limit: int = DEFAULT_DISTINCT_VALUES_LIMIT
) -> tuple[list[str], bool]:
    """Distinct values of one JSONB `row_data` field across a dataset's rows — built for long-format
    metric-name enumeration (`StructuredDataset.metric_name_column`), not a general-purpose
    faceting endpoint. A real SQL DISTINCT rather than deriving this from an already-bounded row
    sample: the dashboard's own row fetches are capped at `MAX_ROWS_PER_DATASET` for aggregation
    cost reasons, but a rarer metric could easily be absent from that sample while still being a
    real, real metric this dataset reports on — the vocabulary (what metrics EXIST) and the
    aggregation (compute stats over up to N rows) are different concerns with different correct
    bounds.

    Returns `(values, truncated)` — `truncated` is a real `COUNT(DISTINCT ...)` comparison, not an
    approximation from `len(values) == limit` (which would be wrong exactly when the true count
    equals the limit). Every caller must surface `truncated` (e.g. DatasetVocabulary's own
    `metrics_truncated` field) rather than silently dropping it, the same "never truncate quietly"
    discipline this session's other fixes already established for data.query_uploads and
    insight.generate_findings."""
    column_expr = StructuredDatasetRow.row_data[column_name].astext
    base_filter = (StructuredDatasetRow.dataset_id == dataset_id, column_expr.is_not(None))

    total_distinct = (
        await session.execute(select(func.count(func.distinct(column_expr))).where(*base_filter))
    ).scalar_one()

    result = await session.execute(
        select(column_expr).where(*base_filter).distinct().order_by(column_expr).limit(limit)
    )
    values = [v for (v,) in result.all() if v]
    return values, total_distinct > limit


async def list_ready_datasets_by_report_type(
    session: AsyncSession, tenant_id: uuid.UUID, report_type: str, limit: int
) -> list[StructuredDataset]:
    """Sibling datasets for a trend series — same report_type, oldest of the most-recent `limit`
    first (a trend line reads left-to-right chronologically), ordered by reporting_period_start
    where known, falling back to created_at for datasets whose period couldn't be inferred (both
    NULL-safe: Postgres sorts NULLS LAST by default on ASC, which is what we want here — an
    unperiodized dataset sorts after its dated siblings, not arbitrarily first)."""
    result = await session.execute(
        select(StructuredDataset)
        .where(
            StructuredDataset.tenant_id == tenant_id,
            StructuredDataset.report_type == report_type,
            StructuredDataset.status == "ready",
        )
        .order_by(StructuredDataset.reporting_period_start.desc(), StructuredDataset.created_at.desc())
        .limit(limit)
    )
    datasets = list(result.scalars().all())
    datasets.reverse()  # oldest first, for a left-to-right trend line
    return datasets
