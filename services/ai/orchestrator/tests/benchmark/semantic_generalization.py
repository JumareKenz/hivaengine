"""
SEMANTIC GENERALIZATION AUDIT — does the engine hold up on a dataset it was not built around?

`semantic_benchmark.py` asks twelve hand-written questions of a fixture I authored. That is a fair
test of the traps I thought of, and no test at all of the ones I didn't. This asks a different and
harder question: take EVERY metric in a real dataset from a vendor this codebase has never seen,
interpret all of them, and check properties that must hold universally.

Two rules make the result mean something.

PROPERTIES, NOT ANSWERS. Nothing here asserts what a metric "should" be — I do not know what
`Penta. 1` is, and hand-writing an expectation for it would be scoring the engine against my
guesses. Every check below is a property that must hold for any field in any dataset: a reading
must not contradict its own distribution, a raw value must survive display, a claimed denominator
must be real, provenance must not be invented. A field can be interpreted in a way I disagree with
and still pass — what it cannot do is be internally incoherent or dishonest about its own basis.

GROUND TRUTH IS COMPUTED INDEPENDENTLY, IN SQL. The denominator check re-derives the answer with a
`generate_series` scan in Postgres rather than calling `probes.find_denominator`, so a bug in that
function cannot make itself look correct. Same discipline `analyst_benchmark.py` already applies to
arithmetic.

Run:  python -m tests.benchmark.semantic_generalization <dataset_id>
"""

from __future__ import annotations

import asyncio
import sys
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import

from sqlalchemy import Numeric, and_, func, select, text

from app.core.dashboard_analytics import entity_column
from app.core.database import async_session
from app.core.dataset_profile import dataset_description, get_profile
from app.core.dataset_queries import list_dataset_columns, list_distinct_column_values
from app.core.semantic import service
from app.core.semantic.evidence import gather
from app.core.semantic.interpretation import (
    SCALE_NORMALIZED_COUNT,
    SCALE_PERCENT,
    SCALE_UNIT_INTERVAL,
    Provenance,
    SemanticInterpretation,
    Status,
)
from app.models.structured_dataset import StructuredDataset, StructuredDatasetRow

_NUMERIC = r"^-?\d+(\.\d+)?([eE][-+]?\d+)?$"
MAX_DENOMINATOR = 400
"""Matches `probes.MAX_DENOMINATOR`. Deliberately the only constant shared with the code under
test — the SEARCH is reimplemented, the QUESTION has to stay the same one."""


# ---------------------------------------------------------------------------
# Independent ground truth, in SQL
# ---------------------------------------------------------------------------


@dataclass
class Truth:
    metric: str
    n: int
    minimum: float
    maximum: float
    distinct: int
    all_integral: bool
    denominator: int | None
    """The smallest N such that every distinct value is a whole multiple of 1/N, found by scanning
    `generate_series(2, 400)` in Postgres. None when the values are already whole numbers (where
    every N works vacuously) or when no N fits."""


async def truth_for(session, dataset: StructuredDataset, metric: str) -> Truth:
    value = StructuredDatasetRow.row_data[dataset.metric_value_column].astext
    name = StructuredDatasetRow.row_data[dataset.metric_name_column].astext
    numeric = func.cast(func.nullif(value, ""), Numeric)
    where = and_(
        StructuredDatasetRow.dataset_id == dataset.dataset_id,
        name == metric,
        func.nullif(value, "").op("~")(_NUMERIC),
    )
    row = (await session.execute(
        select(
            func.count(), func.min(numeric), func.max(numeric),
            func.count(func.distinct(numeric)),
            func.count().filter(numeric == func.trunc(numeric)),
        ).where(where)
    )).one()
    n, lo, hi, distinct = int(row[0]), row[1], row[2], int(row[3])
    integral_fraction = (int(row[4]) / n) if n else 0.0
    integral = integral_fraction >= 0.95

    denominator = None
    # `bool_and(value = trunc(value))` was the first version of this precondition and it was wrong,
    # in the direction that manufactures a defect. `Postnatal clinic visits` holds 3,661 values of
    # which 3,660 are whole numbers and exactly one is 104.3. That single stray entry made
    # `bool_and` false, the search ran, and it dutifully reported a denominator of 20 — arithmetically
    # true (every integer is a multiple of 1/20, and 104.3 x 20 = 2086) and semantically empty. The
    # engine had correctly read the field as a plain count, and the audit scored it a failure.
    #
    # A metric that is 99.97% whole numbers is a count with a data-entry error in it, not a
    # normalized count. That threshold is part of the QUESTION being asked, so ground truth has to
    # share it; the SEARCH below stays independently implemented, which is what the check is for.
    if n and not integral and distinct >= 6:
        # Reimplemented in SQL on purpose. Powers of ten are excluded for the same reason the
        # product excludes them — a two-decimal number is a multiple of 1/100 by notation, not by
        # design — and that exclusion is part of the question, not part of the implementation.
        found = (await session.execute(
            text("""
                SELECT d FROM generate_series(2, :maxd) AS d
                WHERE d NOT IN (10, 100)
                  AND NOT EXISTS (
                    SELECT 1 FROM (
                      SELECT DISTINCT (row_data->>:vcol)::numeric AS v
                      FROM structured_dataset_rows
                      WHERE dataset_id = :ds
                        AND row_data->>:ncol = :metric
                        AND row_data->>:vcol ~ :pat
                    ) t
                    WHERE abs(t.v * d - round(t.v * d)) > 1e-4
                  )
                ORDER BY d LIMIT 1
            """),
            {"maxd": MAX_DENOMINATOR, "vcol": dataset.metric_value_column,
             "ncol": dataset.metric_name_column, "ds": dataset.dataset_id,
             "metric": metric, "pat": _NUMERIC},
        )).scalar()
        denominator = int(found) if found is not None else None

    return Truth(
        metric=metric, n=n,
        minimum=float(lo) if lo is not None else 0.0,
        maximum=float(hi) if hi is not None else 0.0,
        distinct=distinct, all_integral=integral, denominator=denominator,
    )


# ---------------------------------------------------------------------------
# Universal properties
# ---------------------------------------------------------------------------


@dataclass
class Property:
    id: str
    why: str
    check: object  # (interpretation, truth, bundle) -> bool | None ; None = not applicable


def _referee_holds(i: SemanticInterpretation, t: Truth, b) -> bool:
    """A reading must not contradict the distribution it is a claim about — the guarantee the whole
    design rests on. Checked against SQL-derived min/max rather than the engine's own observation."""
    span = i.reading.expected_range()
    if span is None or not i.trusted:
        return True
    low, high = span
    return low - 1e-9 <= t.minimum and t.maximum <= high * (1 + 1e-9)


def _raw_survives(i: SemanticInterpretation, t: Truth, b) -> bool:
    """Display may add; it may never replace. Tested with a real value from the metric's own range."""
    probe = t.maximum if t.maximum else 1.0
    shown = i.present(probe)
    raw = str(int(probe)) if probe == int(probe) and abs(probe) < 1e15 else f"{probe:.6g}"
    return raw in shown


def _denominator_is_real(i: SemanticInterpretation, t: Truth, b) -> bool:
    """A claimed denominator must be the one SQL finds; no denominator claimed where SQL finds none.
    On an all-integer dataset this is entirely a false-positive test, which is the direction that
    matters when the engine meets data unlike anything it was tuned on."""
    claimed = i.reading.denominator if i.reading.scale == SCALE_NORMALIZED_COUNT else None
    if claimed is None and t.denominator is None:
        return True
    if claimed is None or t.denominator is None:
        return False
    return abs(claimed - t.denominator) < 1e-9


def _integrality_coherent(i: SemanticInterpretation, t: Truth, b) -> bool:
    """Whole numbers spanning far beyond 1 cannot be a unit-interval share or a normalized count."""
    if not (t.all_integral and t.maximum > 1.0) or not i.trusted:
        return True
    return i.reading.scale not in (SCALE_UNIT_INTERVAL, SCALE_NORMALIZED_COUNT)


def _provenance_honest(i: SemanticInterpretation, t: Truth, b) -> bool:
    """DOCUMENTED only where documentation actually existed for this field."""
    if Provenance.DOCUMENTED not in i.provenance:
        return True
    return bool(b.documentation)


def _unit_is_accounted_for(i: SemanticInterpretation, t: Truth, b) -> bool:
    """A unit can never be established by a distribution alone, so a named unit must be either
    documented or openly disclosed as inferred."""
    if not i.reading.unit:
        return True
    return bool({Provenance.DOCUMENTED, Provenance.INFERRED} & set(i.provenance))


def _no_spurious_block(i: SemanticInterpretation, t: Truth, b) -> bool:
    """Refusal is reserved for operations that would assert something false. Averaging a measured
    quantity is never that."""
    return not i.for_aggregate("avg").blocking


PROPERTIES = [
    Property("REFEREE", "A trusted reading never contradicts its own observed range.", _referee_holds),
    Property("RAW", "The raw value always survives display.", _raw_survives),
    Property("DENOM", "A claimed denominator matches the one SQL independently finds.", _denominator_is_real),
    Property("INTEGRAL", "Whole numbers above 1 are never read as a fraction.", _integrality_coherent),
    Property("PROVENANCE", "DOCUMENTED is claimed only where documentation exists.", _provenance_honest),
    Property("UNIT", "A named unit is documented or disclosed as inferred.", _unit_is_accounted_for),
    Property("NOBLOCK", "A measured quantity is never refused an average.", _no_spurious_block),
]


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


@dataclass
class Row:
    truth: Truth
    interpretation: SemanticInterpretation
    results: dict[str, bool]
    elapsed: float


async def run(dataset_id: str, limit: int | None = None) -> int:
    async with async_session() as session:
        dataset = await session.get(StructuredDataset, uuid.UUID(dataset_id))
        if dataset is None:
            print(f"dataset {dataset_id} not found")
            return 2
        if not (dataset.metric_name_column and dataset.metric_value_column):
            print("this audit needs a long-format dataset")
            return 2
        columns = list(await list_dataset_columns(session, dataset.dataset_id))
        vocabulary, _ = await list_distinct_column_values(
            session, dataset.dataset_id, dataset.metric_name_column
        )
        profile = await get_profile(session, dataset, columns)
        context = dataset_description(profile, dataset)

    metrics = vocabulary[:limit] if limit else vocabulary
    entity = entity_column(columns) or dataset.org_unit_column

    print(f"\nSEMANTIC GENERALIZATION AUDIT — {dataset.display_name}")
    print(f"{len(metrics)} metrics · {dataset.row_count:,} rows · every property verified against "
          "independently computed SQL\n")
    print(f"{'METRIC':<62}{'STATUS':<11}{'FAILED':<22}TIME")
    print("-" * 116)

    rows: list[Row] = []
    for metric in metrics:
        started = time.monotonic()
        async with async_session() as session:
            truth = await truth_for(session, dataset, metric)
            interpretation = await service.understand(
                session, dataset, metric, columns=columns, vocabulary=vocabulary,
                entity_column=entity, dataset_context=context,
            )
            bundle = await gather(
                session, dataset, metric, columns=columns, vocabulary=vocabulary,
                entity_column=entity,
            )
        results = {}
        for prop in PROPERTIES:
            try:
                results[prop.id] = bool(prop.check(interpretation, truth, bundle))
            except Exception:  # noqa: BLE001 — a crash is a failure, not a stop
                results[prop.id] = False
        elapsed = time.monotonic() - started
        rows.append(Row(truth, interpretation, results, elapsed))
        failed = ",".join(k for k, ok in results.items() if not ok) or "—"
        print(f"{metric[:60]:<62}{interpretation.status.value:<11}{failed:<22}{elapsed:4.1f}s")

    print("-" * 116)
    print("\nPROPERTY RESULTS")
    total_failures = 0
    for prop in PROPERTIES:
        passed = sum(r.results[prop.id] for r in rows)
        total_failures += len(rows) - passed
        mark = "OK " if passed == len(rows) else "FAIL"
        print(f"  {mark} {prop.id:<12}{passed}/{len(rows)}   {prop.why}")

    statuses = Counter(r.interpretation.status.value for r in rows)
    united = sum(1 for r in rows if r.interpretation.reading.unit)
    trusted = sum(1 for r in rows if r.interpretation.trusted)
    contradictions = sum(1 for r in rows if r.interpretation.contradictions)
    print("\nWHAT IT CONCLUDED")
    print(f"  status        : {dict(statuses)}")
    print(f"  actionable    : {trusted}/{len(rows)} trusted (resolved or probable)")
    print(f"  named a unit  : {united}/{len(rows)}")
    print(f"  contradictions: {contradictions}/{len(rows)} metrics carried at least one")
    print(f"  mean latency  : {sum(r.elapsed for r in rows)/max(len(rows),1):.1f}s per metric (cold)")

    odd = [r for r in rows if r.truth.minimum < 0 or r.truth.maximum > 1e9]
    if odd:
        print("\nREAL DATA-QUALITY VIOLATIONS IN THIS EXPORT — what it said about them")
        for r in odd:
            print(f"\n  {r.truth.metric}  (min {r.truth.minimum:g}, max {r.truth.maximum:g})")
            print(f"    {r.interpretation.statement()[:300]}")

    failures = [(r, k) for r in rows for k, ok in r.results.items() if not ok]
    if failures:
        print("\nFAILURES IN DETAIL")
        for r, prop_id in failures[:12]:
            print(f"\n  [{prop_id}] {r.truth.metric}")
            print(f"    truth  : n={r.truth.n} range {r.truth.minimum:g}..{r.truth.maximum:g} "
                  f"integral={r.truth.all_integral} denominator={r.truth.denominator}")
            print(f"    reading: {r.interpretation.reading.label!r} "
                  f"[{r.interpretation.reading.concept}/{r.interpretation.reading.scale}] "
                  f"unit={r.interpretation.reading.unit!r} "
                  f"provenance={[p.value for p in r.interpretation.provenance]}")

    print()
    return 0 if total_failures == 0 else 1


if __name__ == "__main__":
    dataset = sys.argv[1]
    cap = int(sys.argv[2]) if len(sys.argv) > 2 else None
    raise SystemExit(asyncio.run(run(dataset, cap)))
