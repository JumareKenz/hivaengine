"""
Pure aggregation/statistics for the Hivadox Home Dashboard (app/api/v2/dashboard.py) — no I/O, no
database, no LLM. Takes already-loaded rows/columns, returns plain pydantic models. Kept separate
from the FastAPI route layer so every function here is directly unit-testable without a database.

Two deliberate scoping decisions, both because of how `structured_dataset_rows` actually gets
written (app/api/v2/data_uploads.py):

1. **Trend data is computed ACROSS datasets sharing a report_type, never by bucketing dates WITHIN
   one dataset.** A per-row date/period column that isn't one of phi_taxonomy.py's recognized
   QUASI_DATE_COLUMN_HINTS ("dob", "admission_date", ...) fails closed to UNCLASSIFIED ->
   PSEUDONYMIZE at upload time — a plain "Month" or "Report Date" column would be silently
   tokenized into an opaque, unsortable `phi_tok_...` string, making within-row date-bucketing
   unreliable in the general case. `StructuredDataset.reporting_period_start/end`, by contrast, is
   computed from the RAW rows before any transform runs (app/core/period_inference.py, called
   before the transform loop) and stored as a plain dataset-level fact — safe, and already exactly
   what "which period does this dataset represent" means elsewhere in this codebase
   (insight.compare_periods treats two DATASETS as two periods, not two date ranges within one).
   So: one trend point per (dataset, group), ordered by reporting_period_start.

2. **Outlier "entity" labels are never assumed to be human-readable.** If the dataset has a column
   classified `provider_identifier`, its value is already a `phi_tok_...` token (tokenized at write
   time, before these functions ever see a row) — used as-is, exactly as safe here as it is
   anywhere else `structured_dataset_rows` is read. If there's no such column, the group value (or
   a row-index fallback) is used instead — never a guess at which column "looks like a name".
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel

from app.core.phi_taxonomy import PhiClassification

if TYPE_CHECKING:
    from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn

MIN_PEER_GROUP_SIZE = 5
"""Below this many peers, a percentile is statistically meaningless — same "honest fallback over a
forced guess" posture as report_type/semantic_label elsewhere in this pipeline: that group's
outlier detection is skipped and disclosed as skipped, not silently computed on 2-3 points."""

OUTLIER_PERCENTILE_THRESHOLD = 10.0
"""An entity in the bottom or top 10% of its peer group is flagged. Chosen over a raw
count/multiplier because it scales with peer-group size instead of hardcoding a headcount."""

MAX_ROWS_PER_DATASET = 5000
"""Bound on how many rows of any one dataset these functions aggregate over — admin-uploaded
spreadsheet-sized files, not a live production table (same order-of-magnitude reasoning
app/fabric/insight.py's MAX_ROWS_FOR_FINDINGS uses, scaled up since this is arithmetic aggregation,
not per-row LLM context)."""

MAX_DATASETS_IN_TREND = 12
"""How many of a report_type's most recent datasets a trend series spans — a dashboard trend line,
not an unbounded historical archive."""


# ---------------------------------------------------------------------------
# Percentile
# ---------------------------------------------------------------------------

def percentile_rank(value: float, population: list[float]) -> float:
    """0-100. Mean-rank method (ties share the average of the ranks they'd occupy) — chosen over a
    strict "count below" definition specifically so a value tied with several others doesn't land
    at an arbitrarily low percentile just because of how the tie happens to be broken."""
    if not population:
        return 50.0
    below = sum(1 for v in population if v < value)
    equal = sum(1 for v in population if v == value)
    return ((below + 0.5 * equal) / len(population)) * 100.0


def _numeric(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Peer comparison — group-level percentile (e.g. "how does Cardiology compare to other departments")
# ---------------------------------------------------------------------------

class GroupComparison(BaseModel):
    group: str
    mean: float
    n: int
    percentile_among_peers: float | None
    """None when there are fewer than 2 groups — a percentile among one group is meaningless."""


def compute_peer_comparison(rows: list[dict], group_by: str, metric_column: str) -> list[GroupComparison]:
    sums: dict[str, float] = {}
    counts: dict[str, int] = {}
    for row in rows:
        group = row.get(group_by)
        value = _numeric(row.get(metric_column))
        if group is None or value is None:
            continue
        sums[group] = sums.get(group, 0.0) + value
        counts[group] = counts.get(group, 0) + 1

    means = {group: sums[group] / counts[group] for group in sums}
    population = list(means.values())
    multi_group = len(means) >= 2

    return sorted(
        (
            GroupComparison(
                group=group,
                mean=mean,
                n=counts[group],
                percentile_among_peers=percentile_rank(mean, population) if multi_group else None,
            )
            for group, mean in means.items()
        ),
        key=lambda g: g.mean,
        reverse=True,
    )


# ---------------------------------------------------------------------------
# Outliers — entity-level percentile within its own peer group
# ---------------------------------------------------------------------------

class OutlierEntry(BaseModel):
    entity: str
    """A provider_identifier column's (already-tokenized) value if the dataset has one, else the
    group value, else a row-index fallback — see module docstring point 2."""
    group: str
    metric: str
    value: float
    peer_median: float
    percentile: float
    deviation_pct: float
    """(value - peer_median) / peer_median * 100 — magnitude context a percentile alone doesn't
    convey. 0.0 when peer_median is 0 (avoids a division by zero for a legitimately zero baseline)."""
    direction: str  # "above" | "below"


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def compute_outliers(
    rows: list[dict],
    group_by: str | None,
    metric_column: str,
    entity_column: str | None,
) -> list[OutlierEntry]:
    """Peer group = rows sharing the same group_by value (or the whole dataset if group_by is
    None). Groups smaller than MIN_PEER_GROUP_SIZE are skipped entirely — not flagged on a
    statistically meaningless sample."""
    by_group: dict[str, list[tuple[str, float]]] = {}
    for index, row in enumerate(rows):
        value = _numeric(row.get(metric_column))
        if value is None:
            continue
        group = row.get(group_by) if group_by else "__all__"
        if group is None:
            continue
        entity = (row.get(entity_column) if entity_column else None) or group or f"row_{index}"
        by_group.setdefault(group, []).append((entity, value))

    outliers: list[OutlierEntry] = []
    for group, entries in by_group.items():
        if len(entries) < MIN_PEER_GROUP_SIZE:
            continue
        values = [v for _, v in entries]
        peer_median = _median(values)
        for entity, value in entries:
            pct = percentile_rank(value, values)
            if pct > OUTLIER_PERCENTILE_THRESHOLD and pct < (100.0 - OUTLIER_PERCENTILE_THRESHOLD):
                continue
            deviation_pct = ((value - peer_median) / peer_median * 100.0) if peer_median else 0.0
            outliers.append(
                OutlierEntry(
                    entity=str(entity),
                    group=str(group) if group != "__all__" else "all",
                    metric=metric_column,
                    value=value,
                    peer_median=peer_median,
                    percentile=pct,
                    deviation_pct=deviation_pct,
                    direction="above" if value >= peer_median else "below",
                )
            )

    outliers.sort(key=lambda o: min(o.percentile, 100.0 - o.percentile))
    return outliers


# ---------------------------------------------------------------------------
# Trend — one point per (dataset, group), across datasets sharing a report_type
# ---------------------------------------------------------------------------

class TrendPoint(BaseModel):
    dataset_id: str
    period_label: str
    """reporting_period_start (date only) if known, else the dataset's created_at date — always
    populated, never blank, so a chart always has an x-axis label."""
    group: str
    value: float


def compute_trend_series(
    datasets_with_rows: list[tuple[str, str, list[dict]]],
    group_by: str,
    metric_column: str,
) -> list[TrendPoint]:
    """`datasets_with_rows`: (dataset_id, period_label, rows) tuples, already ordered oldest-first
    and already capped to MAX_DATASETS_IN_TREND/MAX_ROWS_PER_DATASET by the caller (this function
    doesn't own dataset selection, only the arithmetic)."""
    points: list[TrendPoint] = []
    for dataset_id, period_label, rows in datasets_with_rows:
        for group, mean, _n in _group_means(rows, group_by, metric_column):
            points.append(TrendPoint(dataset_id=dataset_id, period_label=period_label, group=group, value=mean))
    return points


def _group_means(rows: list[dict], group_by: str, metric_column: str) -> list[tuple[str, float, int]]:
    sums: dict[str, float] = {}
    counts: dict[str, int] = {}
    for row in rows:
        group = row.get(group_by)
        value = _numeric(row.get(metric_column))
        if group is None or value is None:
            continue
        sums[group] = sums.get(group, 0.0) + value
        counts[group] = counts.get(group, 0) + 1
    return [(group, sums[group] / counts[group], counts[group]) for group in sums]


# ---------------------------------------------------------------------------
# Insight cards — deterministic templates, never freeform LLM text
# ---------------------------------------------------------------------------

class InsightCard(BaseModel):
    text: str
    metric: str
    severity: str  # "notable" | "info"


MAX_INSIGHT_CARDS = 5
"""Same cap app/fabric/insight.py's GenerateFindingsCapability uses for LLM findings — a dashboard
front page, not an exhaustive report."""


def render_insight_cards(
    outliers_by_metric: dict[str, list[OutlierEntry]],
    metric_display_names: dict[str, str],
    org_unit_level_label: str | None,
) -> list[InsightCard]:
    """Builds cards from real outlier counts already computed by compute_outliers — every number
    in the text is real, nothing here calls an LLM. `{entity}`/`{value}` are never interpolated
    into the sentence itself (only a count and a metric/group name are) specifically so a
    provider-identifier token can never end up embedded in prose — see ADR-011's 2026-08-07 update
    for why that matters even though it wouldn't be a raw-value leak either way."""
    unit_label = (org_unit_level_label or "group").lower()
    cards: list[InsightCard] = []
    for metric, outliers in outliers_by_metric.items():
        below = [o for o in outliers if o.direction == "below" and o.percentile <= OUTLIER_PERCENTILE_THRESHOLD]
        if not below:
            continue
        display_name = metric_display_names.get(metric, metric)
        groups = sorted({o.group for o in below})
        groups_text = groups[0] if len(groups) == 1 else f"{len(groups)} {unit_label}s"
        cards.append(
            InsightCard(
                text=(
                    f"{len(below)} entit{'y is' if len(below) == 1 else 'ies are'} in the bottom "
                    f"{int(OUTLIER_PERCENTILE_THRESHOLD)}% for {display_name}, in {groups_text}."
                ),
                metric=metric,
                severity="notable",
            )
        )

    cards.sort(key=lambda c: c.text, reverse=False)
    return cards[:MAX_INSIGHT_CARDS]


# ---------------------------------------------------------------------------
# Freshness
# ---------------------------------------------------------------------------

class FreshnessSummary(BaseModel):
    last_upload_at: str
    period_start: str | None
    period_end: str | None
    newer_upload_available: bool


# ---------------------------------------------------------------------------
# Shared row/column helpers — relocated from app/api/v2/dashboard.py so
# app/fabric/dataset_ranking.py (data.rank_uploads) can reuse the identical logic instead of
# re-deriving it. Two callers computing "which rows/column represent this metric" independently
# is exactly the shape of bug Finding 4 (2026-08-09) found: divergent answers to the same question
# from two code paths that were supposed to agree. Still pure — no I/O, no database — the caller
# owns loading `rows`/`columns` first.
# ---------------------------------------------------------------------------

def rows_for_metric(rows: list[dict], dataset: "StructuredDataset", metric: str) -> list[dict]:
    """For a long-format dataset (StructuredDataset.metric_name_column set), `metric` is a METRIC
    NAME — a value of that column, e.g. "Time in In Basket per Day" — not a column name, so the
    rows to aggregate over are only the ones naming this specific metric. Blending every metric's
    rows together (the pre-fix behavior) mixed numbers from unrelated measurements into one
    incomparable pool. For the normal one-column-per-metric shape, every row applies unchanged."""
    if dataset.metric_name_column and dataset.metric_value_column:
        return [r for r in rows if r.get(dataset.metric_name_column) == metric]
    return rows


def value_column_for_metric(dataset: "StructuredDataset", metric: str) -> str:
    """The column this module's own aggregation functions should actually read a number from —
    `metric` itself for the normal shape (it already IS a column name), or the dataset's one
    shared `metric_value_column` for a long-format dataset (see rows_for_metric)."""
    if dataset.metric_name_column and dataset.metric_value_column:
        return dataset.metric_value_column
    return metric


def entity_column(columns: list["StructuredDatasetColumn"]) -> str | None:
    """The first provider_identifier column, if any — its stored value is already a phi_tok_...
    token (tokenized at write time), so using it as an outlier's "entity" label is safe by
    construction, not something this function needs to protect separately."""
    for c in columns:
        if c.classification == PhiClassification.PROVIDER_IDENTIFIER.value:
            return c.column_name
    return None
