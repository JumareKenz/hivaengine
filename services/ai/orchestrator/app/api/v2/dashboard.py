"""
Hivadox Home Dashboard — `GET /api/v2/analytics/dashboard/summary` (insight cards + freshness) and
`GET /api/v2/analytics/dashboard/metrics` (trends, peer-comparison/percentile, outliers). Both read
only `structured_dataset_rows`, which is already de-identified at write time
(app/api/v2/data_uploads.py) — no new tokenization plumbing needed here, see
app/core/dashboard_analytics.py's module docstring for the two PHI-adjacent design decisions this
router depends on (trend is cross-dataset, not within-row date bucketing; outlier "entity" values
are used exactly as stored, never resolved or guessed at).

Split into two endpoints deliberately, not one: `/summary` is cheap (template narration + a light
freshness check) and its natural cache lifetime is "until the next upload"; `/metrics` does the
heavier per-metric aggregation (trend spans multiple sibling datasets) and is meant to be
cached/refreshed independently, and per-metric so a frontend can lazy-load one chart at a time.
"""

import uuid
from datetime import timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v2.data_uploads import DatasetVocabulary, build_dataset_vocabulary
from app.core.auth import get_current_user
from app.core.dashboard_analytics import (
    MAX_DATASETS_IN_TREND,
    MAX_ROWS_PER_DATASET,
    FreshnessSummary,
    GroupComparison,
    InsightCard,
    OutlierEntry,
    TrendPoint,
    compute_outliers,
    compute_peer_comparison,
    compute_trend_series,
    entity_column as _entity_column,
    render_insight_cards,
    rows_for_metric as _rows_for_metric,
    value_column_for_metric as _value_column_for_metric,
)
from app.core.database import get_db
from app.core.dataset_queries import (
    get_most_recent_ready_dataset,
    get_tenant_dataset,
    list_dataset_columns,
    list_dataset_row_data,
    list_distinct_column_values,
    list_ready_datasets_by_report_type,
    list_tenant_datasets,
)
from app.core.graph_state import UserContext
from app.core.phi_taxonomy import is_safe_grouping_column
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn
from app.repositories.tenant_repo import TenantRepository

router = APIRouter(prefix="/api/v2/analytics/dashboard", tags=["dashboard"])


async def _resolve_dataset(db: AsyncSession, tenant_id: uuid.UUID, dataset_id: str | None) -> StructuredDataset:
    if dataset_id:
        try:
            dataset_uuid = uuid.UUID(dataset_id)
        except ValueError:
            raise HTTPException(status_code=422, detail=f"{dataset_id!r} is not a valid dataset id.")
        dataset = await get_tenant_dataset(db, tenant_id, dataset_uuid)
        if dataset is None:
            raise HTTPException(status_code=404, detail=f"Dataset {dataset_id!r} does not exist.")
        return dataset

    dataset = await get_most_recent_ready_dataset(db, tenant_id)
    if dataset is None:
        raise HTTPException(status_code=404, detail="This organization has no ready uploaded dataset yet.")
    return dataset


async def _vocabulary(
    db: AsyncSession, dataset: StructuredDataset, columns: list[StructuredDatasetColumn]
) -> DatasetVocabulary:
    metric_names, metrics_truncated = (
        await list_distinct_column_values(db, dataset.dataset_id, dataset.metric_name_column)
        if dataset.metric_name_column
        else (None, False)
    )
    return build_dataset_vocabulary(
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


def _period_label(dataset: StructuredDataset) -> str:
    if dataset.reporting_period_start:
        return dataset.reporting_period_start.date().isoformat()
    return dataset.created_at.date().isoformat()


def _validate_group_by(group_by: str | None, columns: list[StructuredDatasetColumn]) -> str | None:
    if group_by is None:
        return None
    by_name = {c.column_name: c for c in columns}
    column = by_name.get(group_by)
    if column is None:
        raise HTTPException(status_code=422, detail=f"Dataset has no column named {group_by!r}.")
    if not is_safe_grouping_column(column.classification, column.transform_strategy):
        raise HTTPException(
            status_code=422,
            detail=f"Column {group_by!r} is classified {column.classification!r} — not safe to group by.",
        )
    return group_by


# ---------------------------------------------------------------------------
# GET /summary
# ---------------------------------------------------------------------------

class DashboardSummaryOut(BaseModel):
    dataset_id: str
    src: DatasetVocabulary
    insight_cards: list[InsightCard]
    freshness: FreshnessSummary


@router.get("/summary", response_model=DashboardSummaryOut)
async def get_dashboard_summary(
    dataset_id: str | None = None,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> DashboardSummaryOut:
    tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(
        user.tenant_id, display_name=user.display_name
    )
    dataset = await _resolve_dataset(db, tenant.tenant_id, dataset_id)
    columns = await list_dataset_columns(db, dataset.dataset_id)
    vocabulary = await _vocabulary(db, dataset, columns)
    rows = await list_dataset_row_data(db, dataset.dataset_id, MAX_ROWS_PER_DATASET)
    entity_column = _entity_column(columns)

    outliers_by_metric = {
        metric: compute_outliers(
            _rows_for_metric(rows, dataset, metric),
            dataset.org_unit_column,
            _value_column_for_metric(dataset, metric),
            entity_column,
        )
        for metric in vocabulary.metrics
    }
    display_names = {metric: info.display_name for metric, info in vocabulary.metrics.items()}
    cards = render_insight_cards(outliers_by_metric, display_names, vocabulary.org_unit_level_label)

    siblings = await list_tenant_datasets(db, tenant.tenant_id)
    newer_available = any(
        s.status == "ready"
        and s.report_type == dataset.report_type
        and s.created_at > dataset.created_at
        for s in siblings
    )
    freshness = FreshnessSummary(
        last_upload_at=dataset.created_at.astimezone(timezone.utc).isoformat(),
        period_start=dataset.reporting_period_start.date().isoformat() if dataset.reporting_period_start else None,
        period_end=dataset.reporting_period_end.date().isoformat() if dataset.reporting_period_end else None,
        newer_upload_available=newer_available,
    )

    return DashboardSummaryOut(dataset_id=str(dataset.dataset_id), src=vocabulary, insight_cards=cards, freshness=freshness)


# ---------------------------------------------------------------------------
# GET /metrics
# ---------------------------------------------------------------------------

class MetricBlock(BaseModel):
    metric: str
    display_name: str
    unit: str | None
    peer_comparison: list[GroupComparison]
    outliers: list[OutlierEntry]
    trend: list[TrendPoint]
    provider_identifier_column: str | None
    """The `column_name` to pass to `data.resolve_provider_names` alongside this dataset's
    `dataset_id` to resolve this metric's `outliers[].entity` values — the exact same
    `_entity_column(columns)` result already used to populate `entity` below, not a separate
    lookup, so this can never point at a column the capability would refuse. None when the
    dataset has no `provider_identifier`-classified column at all, in which case `entity` is
    already a non-identifying group label and needs no resolution."""


class DashboardMetricsOut(BaseModel):
    dataset_id: str
    src: DatasetVocabulary
    group_by: str | None
    metrics: list[MetricBlock]


@router.get("/metrics", response_model=DashboardMetricsOut)
async def get_dashboard_metrics(
    dataset_id: str | None = None,
    metric: str | None = None,
    group_by: str | None = Query(default=None, description="Overrides the dataset's own org-unit column."),
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> DashboardMetricsOut:
    tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(
        user.tenant_id, display_name=user.display_name
    )
    dataset = await _resolve_dataset(db, tenant.tenant_id, dataset_id)
    columns = await list_dataset_columns(db, dataset.dataset_id)
    vocabulary = await _vocabulary(db, dataset, columns)

    if metric is not None and metric not in vocabulary.metrics:
        raise HTTPException(status_code=422, detail=f"{metric!r} is not a known metric on this dataset.")
    metrics_to_compute = [metric] if metric else list(vocabulary.metrics.keys())

    effective_group_by = _validate_group_by(group_by, columns) if group_by else dataset.org_unit_column

    rows = await list_dataset_row_data(db, dataset.dataset_id, MAX_ROWS_PER_DATASET)
    entity_column = _entity_column(columns)

    # Trend spans this dataset's report_type siblings — loaded once, reused across every metric
    # being computed this call, not re-queried per metric.
    sibling_datasets = []
    sibling_rows: dict[str, list[dict]] = {}
    if dataset.report_type:
        sibling_datasets = await list_ready_datasets_by_report_type(
            db, tenant.tenant_id, dataset.report_type, MAX_DATASETS_IN_TREND
        )
        for sibling in sibling_datasets:
            sibling_rows[str(sibling.dataset_id)] = (
                rows if sibling.dataset_id == dataset.dataset_id
                else await list_dataset_row_data(db, sibling.dataset_id, MAX_ROWS_PER_DATASET)
            )

    blocks: list[MetricBlock] = []
    for m in metrics_to_compute:
        info = vocabulary.metrics[m]
        metric_rows = _rows_for_metric(rows, dataset, m)
        value_column = _value_column_for_metric(dataset, m)
        peer_comparison = (
            compute_peer_comparison(metric_rows, effective_group_by, value_column) if effective_group_by else []
        )
        outliers = compute_outliers(metric_rows, effective_group_by, value_column, entity_column)
        trend = (
            compute_trend_series(
                [
                    (
                        str(s.dataset_id),
                        _period_label(s),
                        _rows_for_metric(sibling_rows[str(s.dataset_id)], dataset, m),
                    )
                    for s in sibling_datasets
                ],
                effective_group_by,
                value_column,
            )
            if effective_group_by and sibling_datasets
            else []
        )
        blocks.append(
            MetricBlock(
                metric=m, display_name=info.display_name, unit=info.unit,
                peer_comparison=peer_comparison, outliers=outliers, trend=trend,
                provider_identifier_column=entity_column,
            )
        )

    return DashboardMetricsOut(
        dataset_id=str(dataset.dataset_id), src=vocabulary, group_by=effective_group_by, metrics=blocks
    )
