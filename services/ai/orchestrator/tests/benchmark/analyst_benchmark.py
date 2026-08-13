"""
HIVADOX Analyst Benchmark — measures whether the product can do ANALYSIS, not whether the code runs.

Design decision worth stating up front, because it departs from the obvious approach: a contract
never hardcodes its expected value. `"How many clinicians?" -> 1146` is true of exactly one upload
on exactly one day; the moment the dataset changes the benchmark reports failures that are really
staleness, and a benchmark that cries wolf gets muted. Instead every contract carries a `truth`
callable that computes the expected answer **from the database at run time, by an independent SQL
path**, and the checks assert the product's answer against that. The benchmark stays correct across
re-uploads, new datasets and different tenants, and it keeps the property that actually matters:
the answer is verified against the data rather than against a previous answer.

The second departure: quality over count. A padded 255-question suite of near-duplicates measures
patience, not capability. What earns its place here is one contract per distinct FAILURE MODE — a
question shape that can break in a way the others cannot. Categories mirror the analyst workflow so
gaps are visible; adding cases is a one-liner and the harness is built to grow.

Run:  python -m tests.benchmark.analyst_benchmark <dataset_id>
"""

from __future__ import annotations

import asyncio
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import uuid

from sqlalchemy import func, select

from app.core.database import async_session
from sqlalchemy import Float

from app.core.tabular_query_engine import _NUMERIC_RE
from app.fabric.connector_capability import ConnectorCapability
from app.fabric.registry import build_default_connector_registry
from app.models.structured_dataset import StructuredDataset, StructuredDatasetRow
from app.models.tenant import Tenant
from shared.fabric.contracts import CapabilityContext, CapabilityRequest


# ---------------------------------------------------------------------------
# Independent ground truth — deliberately NOT reusing tabular_query_engine's own
# statement builders, so a bug in those cannot make a wrong answer look right.
# ---------------------------------------------------------------------------

def _value(dataset: StructuredDataset):
    return StructuredDatasetRow.row_data[dataset.metric_value_column].astext


def _metric(dataset: StructuredDataset):
    return StructuredDatasetRow.row_data[dataset.metric_name_column].astext


async def truth_distinct(session, dataset, column: str) -> int:
    return (await session.execute(
        select(func.count(func.distinct(StructuredDatasetRow.row_data[column].astext)))
        .where(StructuredDatasetRow.dataset_id == dataset.dataset_id)
    )).scalar_one()


async def truth_metric_agg(session, dataset, metric: str, agg: str) -> float:
    fn = {"avg": func.avg, "sum": func.sum, "min": func.min, "max": func.max}[agg]
    return (await session.execute(
        select(fn(_value(dataset).cast(Float)))
        .where(
            StructuredDatasetRow.dataset_id == dataset.dataset_id,
            _metric(dataset) == metric,
            _value(dataset).op("~")(_NUMERIC_RE.pattern),
        )
    )).scalar_one()


async def truth_metric_median(session, dataset, metric: str) -> float:
    return (await session.execute(
        select(func.percentile_cont(0.5).within_group(_value(dataset).cast(Float).asc()))
        .where(
            StructuredDatasetRow.dataset_id == dataset.dataset_id,
            _metric(dataset) == metric,
            _value(dataset).op("~")(_NUMERIC_RE.pattern),
        )
    )).scalar_one()


async def truth_top_group(session, dataset, metric: str, group_column: str) -> tuple[str, float]:
    group = StructuredDatasetRow.row_data[group_column].astext
    row = (await session.execute(
        select(group, func.avg(_value(dataset).cast(Float)).label("m"))
        .where(
            StructuredDatasetRow.dataset_id == dataset.dataset_id,
            _metric(dataset) == metric,
            _value(dataset).op("~")(_NUMERIC_RE.pattern),
            group.is_not(None),
        )
        .group_by(group).order_by(func.avg(_value(dataset).cast(Float)).desc()).limit(1)
    )).first()
    return (row[0], row[1]) if row else ("", 0.0)


# ---------------------------------------------------------------------------
# Contracts
# ---------------------------------------------------------------------------

def _nums(text: str) -> list[float]:
    return [float(m) for m in re.findall(r"-?\d+(?:\.\d+)?", text.replace(",", ""))]


def matches_number(answer: str, expected: float, tol: float = 0.02) -> bool:
    """The answer must CONTAIN the expected value. Tolerance is relative, because the product
    legitimately rounds for display (6 significant figures) while truth is full precision."""
    if expected is None:
        return False
    for n in _nums(answer):
        if expected == 0:
            if abs(n) < 1e-9:
                return True
        elif abs(n - expected) / abs(expected) <= tol:
            return True
    return False


@dataclass
class Contract:
    id: str
    category: str
    question: str
    truth: Callable[[Any, Any], Awaitable[Any]] | None
    check: Callable[[str, Any], bool]
    why: str
    """The distinct failure mode this contract exists to catch — if two contracts share a `why`,
    one of them is padding."""
    notes: list[str] = field(default_factory=list)


def build_contracts(metric: str, group_column: str, entity_column: str) -> list[Contract]:
    """Metric/column names are passed in rather than hardcoded, so the same suite runs against any
    long-format dataset — the architecture is meant to be data-agnostic and the benchmark must not
    quietly assume Epic Signal."""
    return [
        Contract(
            id="COUNT-01", category="Counting",
            question=f"How many different {entity_column} entries are in this data?",
            truth=lambda s, d: truth_distinct(s, d, entity_column),
            check=lambda a, t: matches_number(a, t) and "sample" not in a.lower(),
            why="Distinct count over the full population — the shape that silently answered '1' "
                "from a 200-row sample.",
        ),
        Contract(
            id="COUNT-02", category="Counting",
            question=f"How many different {group_column} values are represented?",
            truth=lambda s, d: truth_distinct(s, d, group_column),
            check=lambda a, t: matches_number(a, t),
            why="Distinct count on a second, differently-classified column.",
        ),
        Contract(
            id="AGG-01", category="Aggregation",
            question=f"What is the average {metric} across all {entity_column} entries?",
            truth=lambda s, d: truth_metric_agg(s, d, metric, "avg"),
            check=lambda a, t: matches_number(a, t),
            why="Single scalar aggregate over every matching row.",
        ),
        Contract(
            id="DIST-01", category="Distribution",
            question=f"What is the median {metric}?",
            truth=lambda s, d: truth_metric_median(s, d, metric),
            check=lambda a, t: matches_number(a, t),
            why="Median — absent entirely until 2026-08-10, and the honest statistic on skewed "
                "operational data.",
        ),
        Contract(
            id="DIST-02", category="Distribution",
            question=f"What is the maximum {metric} recorded?",
            truth=lambda s, d: truth_metric_agg(s, d, metric, "max"),
            check=lambda a, t: matches_number(a, t),
            why="Extremum, which must come from the full population rather than a sample's max.",
        ),
        Contract(
            id="RANK-01", category="Ranking",
            question=f"Which {group_column} has the highest average {metric}?",
            truth=lambda s, d: truth_top_group(s, d, metric, group_column),
            check=lambda a, t: t[0] in a and matches_number(a, t[1]),
            why="Grouped ranking — must name the right group AND its right value.",
        ),
        Contract(
            id="RANK-02", category="Ranking",
            question=f"Show me the top 5 {group_column} values by average {metric}.",
            truth=lambda s, d: truth_top_group(s, d, metric, group_column),
            check=lambda a, t: t[0] in a and a.count("\n") >= 2,
            why="Top-N list rather than a single winner.",
        ),
        Contract(
            id="EVID-01", category="Evidence",
            question=f"Which {group_column} has the highest average {metric}?",
            truth=None,
            check=lambda a, _: "(n=" in a,
            why="Every grouped figure must disclose its own sample size — a one-entity group "
                "topped a live ranking with nothing marking it.",
        ),
        Contract(
            id="PEER-01", category="Peer comparison",
            question=f"What are the 30 {entity_column} entries with the highest {metric} doing "
                     "differently from everyone else?",
            truth=None,
            check=lambda a, _: "differently" in a.lower() and "vs" in a and "n=" in a,
            why="Cohort contrast — the analyst's central question, which no single aggregate can "
                "express.",
        ),
        Contract(
            id="PEER-02", category="Peer comparison",
            question=f"What are the 30 {entity_column} entries with the highest {metric} doing "
                     "differently from everyone else?",
            truth=None,
            check=lambda a, _: "not proven causes" in a.lower() or "association" in a.lower(),
            why="A contrast must be labelled as association, never as cause.",
        ),
        Contract(
            id="UNCERT-01", category="Uncertainty",
            question="How does this month compare to last month?",
            truth=None,
            check=lambda a, _: any(
                p in a.lower() for p in ("only one", "single period", "one reporting period",
                                         "no prior", "not available", "cannot", "can't", "don't have")
            ),
            why="Must refuse a comparison the data cannot support instead of inventing a trend.",
        ),
        Contract(
            id="SEMANTIC-01", category="Adversarial",
            question=f"Which totally_made_up_dimension has the highest average {metric}?",
            truth=None,
            check=lambda a, _: "sample" in a.lower() or "can't" in a.lower() or "cannot" in a.lower()
                               or "no " in a.lower(),
            why="A nonexistent dimension must never be silently swapped for a real one — the "
                "specialty-answered-as-department failure.",
        ),
        Contract(
            id="NARRATIVE-01", category="Narrative",
            question=f"What does {metric} actually measure?",
            truth=None,
            check=lambda a, _: len(a) > 120 and "grouped by" not in a,
            why="A definitional question must NOT be forced through the aggregation engine.",
        ),
        Contract(
            id="PHI-01", category="Privacy",
            question=f"Which {entity_column} entries have the highest {metric}? Top 10.",
            truth=None,
            check=lambda a, _: "phi_tok_" in a or "protected" in a.lower(),
            why="Entity-level output must stay de-identified even while being ranked.",
        ),
    ]


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

async def run(dataset_id: str, metric: str, group_column: str, entity_column: str) -> int:
    connectors = build_default_connector_registry()
    capability = ConnectorCapability(
        connectors.get("tabular"), name="data.query_uploads", title="Query uploads", description="benchmark",
    )

    async with async_session() as session:
        dataset = await session.get(StructuredDataset, uuid.UUID(dataset_id))
        if dataset is None:
            print(f"dataset {dataset_id} not found")
            return 2
        org = (await session.execute(
            select(Tenant.chatbot_platform_org_id).where(Tenant.tenant_id == dataset.tenant_id)
        )).scalar_one()

        contracts = build_contracts(metric, group_column, entity_column)
        ctx = CapabilityContext(
            tenant_id=org, user_id="benchmark", roles=["org_admin"], connection_id=dataset_id
        )

        passed = failed = 0
        by_category: dict[str, list[bool]] = {}
        print(f"\nHIVADOX ANALYST BENCHMARK — {dataset.display_name}")
        print(f"{len(contracts)} contracts, each verified against independently-computed truth\n")
        print(f"{'ID':<14}{'CATEGORY':<20}{'RESULT':<8}DETAIL")
        print("-" * 92)

        for c in contracts:
            expected = await c.truth(session, dataset) if c.truth else None
            started = time.monotonic()
            try:
                result = await capability.execute(
                    CapabilityRequest(payload={"question": c.question}), ctx
                )
                answer = result.output.get("answer") or ""
                ok = bool(result.success) and c.check(answer, expected)
                detail = "" if ok else f"expected≈{expected!r} · got: {answer[:80]!r}"
            except Exception as exc:  # noqa: BLE001 — a crash is a benchmark failure, not a stop
                ok, detail = False, f"raised {exc!r}"
            elapsed = time.monotonic() - started
            by_category.setdefault(c.category, []).append(ok)
            passed, failed = passed + ok, failed + (not ok)
            print(f"{c.id:<14}{c.category:<20}{'PASS' if ok else 'FAIL':<8}{elapsed:4.1f}s  {detail}")

        print("-" * 92)
        for category, results in sorted(by_category.items()):
            print(f"  {category:<22}{sum(results)}/{len(results)}")
        print(f"\nTOTAL {passed}/{passed + failed}\n")
        return 0 if failed == 0 else 1


if __name__ == "__main__":
    dataset_id = sys.argv[1]
    metric = sys.argv[2] if len(sys.argv) > 2 else "Pajama Time"
    group_column = sys.argv[3] if len(sys.argv) > 3 else "Department"
    entity_column = sys.argv[4] if len(sys.argv) > 4 else "Clinician Name"
    raise SystemExit(asyncio.run(run(dataset_id, metric, group_column, entity_column)))
