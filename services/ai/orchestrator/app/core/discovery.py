"""
Runs the proactive-discovery pipeline end to end: scan every metric, pick the ones that actually
separate entities, contrast the resulting cohorts against everyone else, and report what survives.

The pieces already existed in `app/core/tabular_query_engine.py` — and had **no caller anywhere in
the application**. Built, tested, and never connected, which is why "the signals worth
investigating in this dataset" was a question the product could not answer, and why the capability
meant to answer it fell back to narrating a handful of sampled rows instead.

That fallback is what makes this worth wiring rather than deleting. Asked for the five most
important things to tell a hospital operations leader, `insight.generate_findings` returned five
observations about five individual clinicians drawn from a ~50-row sample — "a Rheumatology
physician spends ≈119 minutes a day on documentation" — each true of one person and presented as
an organisational priority. Asked which high-performing practices were worth spreading, it replied
that the dataset contained no examples of high performance at all, while the cohort engine sitting
beside it answered the same question from all 151,244 rows.

Every number this produces is a real Postgres aggregate over every matching row. Long-format only,
for the same reason `validate_cohort_plan` is: a cohort contrast needs (entity, metric, value)
triples, and a wide dataset would have to be unpivoted first — a different SQL construction, left
unbuilt rather than half-built.
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dashboard_analytics import entity_column as pick_entity_column
from app.core.dataset_queries import count_distinct_column_values
from app.core.tabular_query_engine import (
    DISCOVERY_COHORT_SIZE,
    DiscoveredSignal,
    ValidatedCohortComparison,
    build_cohort_statement,
    build_distribution_scan_statement,
    distribution_facts,
    format_discovery_report,
    pick_anchor_metrics,
    signals_from_contrast,
)
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn

logger = logging.getLogger("hiva.core.discovery")


async def run_discovery(
    session: AsyncSession,
    dataset: StructuredDataset,
    columns: list[StructuredDatasetColumn],
    *,
    cohort_size: int = DISCOVERY_COHORT_SIZE,
) -> str | None:
    """The whole pipeline, or `None` when this dataset cannot support it.

    Returns None rather than a hedged report when the shape is wrong (not long-format, no entity
    column) or when nothing clears the evidential bar — an empty finding is more useful than a
    manufactured one, and the caller still has its own fallback.
    """
    metric_name = dataset.metric_name_column
    metric_value = dataset.metric_value_column
    if not metric_name or not metric_value:
        return None

    entity = pick_entity_column(columns)
    if not entity:
        return None

    scan = await session.execute(
        build_distribution_scan_statement(dataset.dataset_id, metric_name, metric_value)
    )
    facts = distribution_facts(scan.all())
    if not facts:
        return None

    anchors = pick_anchor_metrics(facts)
    if not anchors:
        return None

    # Metrics with real coverage — passed to `signals_from_contrast` so a contrast can never be
    # headlined by a metric too sparsely reported to mean anything.
    substantive = {f.metric for f in facts}

    signals: list[DiscoveredSignal] = []
    for anchor in anchors:
        for direction in ("highest", "lowest"):
            query = ValidatedCohortComparison(
                cohort_metric=anchor,
                entity_column=entity,
                metric_name_column=metric_name,
                metric_value_column=metric_value,
                direction=direction,
                cohort_size=cohort_size,
            )
            rows = (await session.execute(build_cohort_statement(query, dataset.dataset_id))).all()
            signals.extend(
                signals_from_contrast(
                    anchor, direction, cohort_size, rows, substantive_metrics=substantive
                )
            )

    if not signals:
        return None

    total_entities = await count_distinct_column_values(session, dataset.dataset_id, entity)
    period_count = await _period_count(session, dataset, columns)

    return format_discovery_report(
        dataset.display_name, entity, signals, facts, total_entities, period_count
    )


async def _period_count(
    session: AsyncSession, dataset: StructuredDataset, columns: list[StructuredDatasetColumn]
) -> int:
    """How many distinct reporting periods the dataset covers.

    The report states it because a single-period dataset silently invalidates every trend and
    before/after question that could be asked of the findings — and this one has exactly one.
    """
    period_column = next(
        (
            c.column_name
            for c in columns
            if "period" in c.column_name.lower() and "start" in c.column_name.lower()
        ),
        None,
    )
    if not period_column:
        return 1
    return await count_distinct_column_values(session, dataset.dataset_id, period_column)
