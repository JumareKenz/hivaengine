"""
The investigation tools — how the reasoner moves from "I think this may be a proportion" to "I
tested it, and it is a count of days out of 28".

Six tools, not sixty. The constraint that shaped the set was: build only what lets the model settle
a semantic question it cannot settle from the initial bundle, and nothing speculative. Each is a
single bounded, parameterized read; none can write, none can reach another tenant's dataset (the
caller resolves the dataset under tenant scope before any of this is reachable), and none returns
a value from a column whose PHI classification forbids disclosure.

`test_denominator` is the one worth explaining, because it is the difference between detecting a
contradiction and RESOLVING one.

    Days with Appointments — name says a count of days, values run 0.0357…0.7857.

Every heuristic available before this called that a proportion, which is true about its shape and
false about its meaning. The 22 distinct values in that metric are 1/28, 3/28, 15/28, 22/28 …:
every one an exact multiple of 1/28. December's reporting window is four weeks. The metric is the
count the name promised, divided by 28.

Nothing lexical finds that. No catalogue contained it. It is recoverable only by hypothesizing a
denominator and testing it against the data — which is precisely the loop this module exists to
support, and it generalizes: any normalized count in any domain, with no knowledge of days,
clinicians, or healthcare anywhere in the implementation.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Numeric, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.phi_taxonomy import is_safe_grouping_column
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow

logger = logging.getLogger("hiva.core.semantic.probes")

_NUMERIC_PATTERN = r"^-?\d+(\.\d+)?([eE][-+]?\d+)?$"

MAX_EXAMPLES = 25
MAX_DISTINCT_FOR_DENOMINATOR = 500
MAX_DENOMINATOR = 400
"""Upper bound on the divisor `test_denominator` will consider. Generous enough for any calendar
window (366), small enough that the search stays trivial and that a large N — which any set of
values satisfies vacuously — cannot be reported as a discovery."""

DENOMINATOR_TOLERANCE = 1e-4
"""Values arrive as text rounded to ~9 decimal places, so an exact multiple of 1/28 lands within
about 1e-8 of a whole number after scaling. 1e-4 absorbs cruder rounding without admitting
coincidence: a value unrelated to N lands this close with probability ~2e-4."""

MIN_DENOMINATOR_MATCH = 0.95
MIN_DISTINCT_FOR_DENOMINATOR = 6
"""Below this, a common denominator is not a finding. Four values are all multiples of 1/4 by
arithmetic, not by design, and reporting that as a discovery would be exactly the kind of
confident noise this system exists to stop producing."""

MAX_BINS = 20
MAX_BREAKDOWN_GROUPS = 8


@dataclass(frozen=True)
class ProbeResult:
    tool: str
    args: dict[str, Any]
    finding: str
    """Prose, because it goes straight back into a prompt and into `investigations` on the stored
    interpretation — a reader auditing why a system believes something needs the sentence, not a
    tensor."""
    data: dict[str, Any] | None = None

    def line(self) -> str:
        rendered = ", ".join(f"{k}={v!r}" for k, v in self.args.items())
        return f"{self.tool}({rendered}) → {self.finding}"


def _value_and_filter(dataset: StructuredDataset, target: str, target_kind: str):
    if target_kind == "metric" and dataset.metric_name_column and dataset.metric_value_column:
        value = StructuredDatasetRow.row_data[dataset.metric_value_column].astext
        return value, StructuredDatasetRow.row_data[dataset.metric_name_column].astext == target
    return StructuredDatasetRow.row_data[target].astext, None


def _conditions(dataset: StructuredDataset, target: str, target_kind: str):
    value, metric_where = _value_and_filter(dataset, target, target_kind)
    conditions = [
        StructuredDatasetRow.dataset_id == dataset.dataset_id,
        func.nullif(value, "").op("~")(_NUMERIC_PATTERN),
    ]
    if metric_where is not None:
        conditions.append(metric_where)
    return func.cast(func.nullif(value, ""), Numeric), conditions


# --- 1. the raw values ----------------------------------------------------------------------


async def value_examples(
    session: AsyncSession, dataset: StructuredDataset, target: str, *,
    target_kind: str = "metric", limit: int = MAX_EXAMPLES,
) -> ProbeResult:
    """The commonest raw values, verbatim.

    Statistics summarize; the literal decimal expansion testifies. `0.107142857` is a summary-proof
    fact — it is 3/28 and nothing else — and a model that can see it reasons about the encoding
    rather than about the range. Numeric only, so no probe can turn into a disclosure channel."""
    numeric, conditions = _conditions(dataset, target, target_kind)
    limit = max(1, min(int(limit), MAX_EXAMPLES))
    rows = (await session.execute(
        select(numeric.label("value"), func.count().label("n"))
        .where(and_(*conditions)).group_by(numeric)
        .order_by(func.count().desc(), numeric.asc()).limit(limit)
    )).all()
    if not rows:
        return ProbeResult("value_examples", {"limit": limit}, "no numeric values found")
    rendered = ", ".join(f"{float(r.value):.9g} (×{r.n})" for r in rows)
    return ProbeResult(
        "value_examples", {"limit": limit},
        f"{len(rows)} most frequent values: {rendered}",
        {"values": [float(r.value) for r in rows]},
    )


# --- 2. the denominator ---------------------------------------------------------------------


POWERS_OF_TEN = frozenset({10, 100})
"""Denominators inside the search range that a decimal number satisfies for free.

Every value written to two decimal places is a whole multiple of 1/100 — that is what two decimal
places MEANS, not a discovery about the quantity. Reporting it as one is worse than reporting
nothing: measured on the wind-fleet benchmark, a capacity factor stored 0.18–0.87 came back read as
"a count out of 100, multiply by 100 for the count itself", which is a confident, investigated, and
completely spurious claim about a plain proportion.

The cost of excluding them is real and accepted: a quantity whose denominator genuinely is 100 —
percent of a hundred-bed ward — is reported as having no common denominator. That failure is
conservative (the model still sees the values and the range and can reason about them), whereas the
failure it prevents is a fabricated finding wearing the authority of a measurement."""


def find_denominator(values: list[float]) -> tuple[int, float] | None:
    """The smallest N for which nearly every value is a whole multiple of 1/N.

    Smallest is essential and not a preference: if every value is a multiple of 1/28 then every
    value is also a multiple of 1/56 and 1/280, so the largest satisfying N is meaningless and the
    smallest is the actual granularity of the data. Pure arithmetic over the numbers — it knows
    nothing about what they measure, which is why it works on a dataset nobody here has seen."""
    usable = [v for v in values if v is not None]
    if len(set(usable)) < MIN_DISTINCT_FOR_DENOMINATOR:
        return None
    if all(abs(v - round(v)) < DENOMINATOR_TOLERANCE for v in usable):
        return None  # already whole numbers; N=1 is not a discovery

    for n in range(2, MAX_DENOMINATOR + 1):
        if n in POWERS_OF_TEN:
            continue
        matched = sum(1 for v in usable if abs(v * n - round(v * n)) < DENOMINATOR_TOLERANCE)
        if matched / len(usable) >= MIN_DENOMINATOR_MATCH:
            return n, matched / len(usable)
    return None


def decimal_places(values: list[float]) -> int | None:
    """How many decimal places the values are recorded to, when they share one.

    Reported instead of a power-of-ten denominator, and it is genuinely useful in its own right:
    "recorded to two decimal places" tells a reasoner that granularity is a property of the export
    format rather than of the quantity, which is exactly the inference the spurious denominator was
    stealing."""
    usable = [v for v in values if v is not None]
    if not usable:
        return None
    for places in range(0, 7):
        scale = 10 ** places
        if all(abs(v * scale - round(v * scale)) < DENOMINATOR_TOLERANCE for v in usable):
            return places
    return None


async def test_denominator(
    session: AsyncSession, dataset: StructuredDataset, target: str, *, target_kind: str = "metric",
) -> ProbeResult:
    """Is this a count divided by something fixed? Answered from the data, not from the name."""
    numeric, conditions = _conditions(dataset, target, target_kind)
    rows = (await session.execute(
        select(func.distinct(numeric).label("value"))
        .where(and_(*conditions)).limit(MAX_DISTINCT_FOR_DENOMINATOR)
    )).all()
    values = [float(r.value) for r in rows if r.value is not None]
    if not values:
        return ProbeResult("test_denominator", {}, "no numeric values to test")

    found = find_denominator(values)
    if found is None:
        places = decimal_places(values)
        precision = (
            f" They are recorded to {places} decimal place(s), which is a property of the export "
            "format and not a denominator."
            if places is not None else ""
        )
        return ProbeResult(
            "test_denominator", {},
            f"no common denominator up to {MAX_DENOMINATOR} explains these {len(values)} distinct "
            f"values — they are not a normalized count.{precision}",
            {"denominator": None, "distinct_tested": len(values), "decimal_places": places},
        )
    n, share = found
    implied = sorted({round(v * n) for v in values})
    return ProbeResult(
        "test_denominator", {},
        f"{share:.0%} of the {len(values)} distinct values are exact multiples of 1/{n}; "
        f"multiplying by {n} yields whole numbers spanning {implied[0]}–{implied[-1]}. This is "
        f"consistent with a count out of {n}, stored normalized.",
        {"denominator": n, "match_fraction": share, "implied_min": implied[0], "implied_max": implied[-1]},
    )


# --- 3. the shape ---------------------------------------------------------------------------


async def histogram(
    session: AsyncSession, dataset: StructuredDataset, target: str, *,
    target_kind: str = "metric", bins: int = 10,
) -> ProbeResult:
    """Equal-width bucket counts. Distinguishes the readings a range cannot: a uniform 0–1 spread,
    a mass piled at zero, and a bimodal flag all share the same min and max."""
    numeric, conditions = _conditions(dataset, target, target_kind)
    bins = max(2, min(int(bins), MAX_BINS))
    bounds = (await session.execute(
        select(func.min(numeric), func.max(numeric)).where(and_(*conditions))
    )).one_or_none()
    if bounds is None or bounds[0] is None:
        return ProbeResult("histogram", {"bins": bins}, "no numeric values found")
    low, high = float(bounds[0]), float(bounds[1])
    if high <= low:
        return ProbeResult("histogram", {"bins": bins}, f"every value is exactly {low:.6g}")

    width = (high - low) / bins
    bucket = func.least(func.floor((numeric - low) / width), bins - 1)
    rows = (await session.execute(
        select(bucket.label("b"), func.count().label("n"))
        .where(and_(*conditions)).group_by(bucket).order_by(bucket)
    )).all()
    counts = {int(r.b): int(r.n) for r in rows}
    total = sum(counts.values()) or 1
    rendered = "; ".join(
        f"[{low + i * width:.4g}, {low + (i + 1) * width:.4g}) {counts.get(i, 0)} ({counts.get(i, 0) / total:.0%})"
        for i in range(bins)
    )
    return ProbeResult("histogram", {"bins": bins}, rendered, {"counts": counts})


# --- 4. a neighbouring field ----------------------------------------------------------------


async def related_field(
    session: AsyncSession, dataset: StructuredDataset, name: str, *,
    vocabulary: list[str] | None = None, columns: list[StructuredDatasetColumn] | None = None,
) -> ProbeResult:
    """The distribution of some OTHER field, so a reading can be checked against its family.

    Resolves the target as a metric name when the dataset is long-format and it appears in the
    vocabulary, otherwise as a column — and refuses a column whose classification forbids
    disclosure, since a distribution over an identifier is still information about identifiers."""
    from app.core.semantic.evidence import observe  # local import: evidence imports nothing here

    kind = "metric"
    if not (vocabulary and name in vocabulary):
        column = next((c for c in (columns or []) if c.column_name == name), None)
        if column is None:
            return ProbeResult("related_field", {"name": name}, f"no field named {name!r} exists here")
        if not is_safe_grouping_column(column.classification, column.transform_strategy):
            return ProbeResult(
                "related_field", {"name": name},
                f"{name!r} is classified {column.classification!r} and its values are not disclosed",
            )
        kind = "column"

    observed = await observe(session, dataset, name, target_kind=kind)
    if observed.count == 0:
        return ProbeResult("related_field", {"name": name}, f"{name!r} holds no numeric values")
    return ProbeResult("related_field", {"name": name}, f"{name!r}: {observed.summary()}")


# --- 5. two fields together -----------------------------------------------------------------


async def compare_fields(
    session: AsyncSession, dataset: StructuredDataset, target: str, other: str, *,
    vocabulary: list[str] | None = None, entity_column: str | None = None,
) -> ProbeResult:
    """Pair two metrics on the same entity and report how they move together.

    This is what tests a claimed relationship rather than asserting one. If a field is supposedly
    `A` normalized by `B`, then A/B is where that shows up — a near-constant ratio confirms it and
    a scattered one refutes it. Long-format only: pairing requires an entity to pair on."""
    if not (dataset.metric_name_column and dataset.metric_value_column and entity_column):
        return ProbeResult(
            "compare_fields", {"other": other},
            "this dataset has no entity column to pair two fields on",
        )
    if vocabulary is not None and other not in vocabulary:
        return ProbeResult("compare_fields", {"other": other}, f"no metric named {other!r} exists here")

    metric = StructuredDatasetRow.row_data[dataset.metric_name_column].astext
    value = func.cast(
        func.nullif(StructuredDatasetRow.row_data[dataset.metric_value_column].astext, ""), Numeric
    )
    entity = StructuredDatasetRow.row_data[entity_column].astext
    numeric = func.nullif(
        StructuredDatasetRow.row_data[dataset.metric_value_column].astext, ""
    ).op("~")(_NUMERIC_PATTERN)

    def side(name: str, label: str):
        return (
            select(entity.label("entity"), value.label(label))
            .where(StructuredDatasetRow.dataset_id == dataset.dataset_id, metric == name, numeric)
            .subquery()
        )

    left, right = side(target, "a"), side(other, "b")
    joined = select(
        func.count().label("n"),
        func.corr(func.cast(left.c.a, Numeric).cast(Numeric), right.c.b).label("corr"),
        func.avg(left.c.a / func.nullif(right.c.b, 0)).label("ratio_mean"),
        func.stddev_samp(left.c.a / func.nullif(right.c.b, 0)).label("ratio_sd"),
        func.percentile_cont(0.5).within_group(
            (left.c.a / func.nullif(right.c.b, 0)).asc()
        ).label("ratio_median"),
    ).select_from(left.join(right, left.c.entity == right.c.entity))

    try:
        row = (await session.execute(joined)).one_or_none()
    except Exception as exc:  # noqa: BLE001 — a probe that fails must not fail the interpretation
        logger.warning("compare_fields(%r, %r) failed: %r", target, other, exc)
        return ProbeResult("compare_fields", {"other": other}, "the comparison could not be computed")

    if row is None or not row.n:
        return ProbeResult(
            "compare_fields", {"other": other},
            f"no entity carries both {target!r} and {other!r}",
        )
    parts = [f"{row.n} entities carry both"]
    if row.corr is not None:
        parts.append(f"correlation r={float(row.corr):.3f}")
    if row.ratio_median is not None:
        parts.append(f"median {target}/{other} = {float(row.ratio_median):.6g}")
    if row.ratio_sd is not None and row.ratio_mean:
        spread = abs(float(row.ratio_sd) / float(row.ratio_mean))
        parts.append(
            f"the ratio is {'nearly constant' if spread < 0.05 else 'not constant'} "
            f"(relative spread {spread:.1%})"
        )
    return ProbeResult("compare_fields", {"other": other}, "; ".join(parts))


# --- 6. across a dimension ------------------------------------------------------------------


async def breakdown(
    session: AsyncSession, dataset: StructuredDataset, target: str, column_name: str, *,
    target_kind: str = "metric", columns: list[StructuredDatasetColumn] | None = None,
) -> ProbeResult:
    """The target averaged across a dimension — does it vary the way the reading implies?

    A metric that is genuinely per-clinician-per-day should differ across departments; one that is
    a constant of the export should not. Gated on `is_safe_grouping_column`, the same single source
    of truth every other grouping path in this service defers to."""
    column = next((c for c in (columns or []) if c.column_name == column_name), None)
    if column is None:
        return ProbeResult("breakdown", {"column": column_name}, f"no column named {column_name!r}")
    if not is_safe_grouping_column(column.classification, column.transform_strategy):
        return ProbeResult(
            "breakdown", {"column": column_name},
            f"{column_name!r} is classified {column.classification!r} and cannot be grouped on",
        )

    numeric, conditions = _conditions(dataset, target, target_kind)
    group = StructuredDatasetRow.row_data[column_name].astext
    rows = (await session.execute(
        select(group.label("g"), func.avg(numeric).label("m"), func.count().label("n"))
        .where(and_(*conditions), group.is_not(None))
        .group_by(group).order_by(func.avg(numeric).desc()).limit(MAX_BREAKDOWN_GROUPS)
    )).all()
    if not rows:
        return ProbeResult("breakdown", {"column": column_name}, "no rows to group")
    rendered = "; ".join(f"{r.g}: mean {float(r.m):.6g} (n={r.n})" for r in rows)
    return ProbeResult(
        "breakdown", {"column": column_name},
        f"top {len(rows)} by mean — {rendered}",
    )


# --- dispatch -------------------------------------------------------------------------------

TOOL_NAMES = ("value_examples", "test_denominator", "histogram", "related_field",
              "compare_fields", "breakdown")


async def run_probe(
    session: AsyncSession, dataset: StructuredDataset, target: str, tool: str, args: dict[str, Any], *,
    target_kind: str = "metric",
    vocabulary: list[str] | None = None,
    columns: list[StructuredDatasetColumn] | None = None,
    entity_column: str | None = None,
) -> ProbeResult:
    """Run one requested probe. An unknown tool or a bad argument is REPORTED, never raised.

    A model that asks for something that does not exist should be told so and given another turn —
    that is a normal part of investigating, and turning it into an exception would abort a
    perfectly recoverable interpretation."""
    args = dict(args or {})
    try:
        if tool == "value_examples":
            return await value_examples(
                session, dataset, target, target_kind=target_kind,
                limit=int(args.get("limit", MAX_EXAMPLES)),
            )
        if tool == "test_denominator":
            return await test_denominator(session, dataset, target, target_kind=target_kind)
        if tool == "histogram":
            return await histogram(
                session, dataset, target, target_kind=target_kind, bins=int(args.get("bins", 10)),
            )
        if tool == "related_field":
            name = str(args.get("name", "")).strip()
            if not name:
                return ProbeResult(tool, args, "related_field needs a 'name' argument")
            return await related_field(
                session, dataset, name, vocabulary=vocabulary, columns=columns,
            )
        if tool == "compare_fields":
            other = str(args.get("other", "")).strip()
            if not other:
                return ProbeResult(tool, args, "compare_fields needs an 'other' argument")
            return await compare_fields(
                session, dataset, target, other, vocabulary=vocabulary, entity_column=entity_column,
            )
        if tool == "breakdown":
            column_name = str(args.get("column", "")).strip()
            if not column_name:
                return ProbeResult(tool, args, "breakdown needs a 'column' argument")
            return await breakdown(
                session, dataset, target, column_name, target_kind=target_kind, columns=columns,
            )
    except Exception as exc:  # noqa: BLE001 — see docstring
        logger.warning("Probe %s(%r) failed on %r: %r", tool, args, target, exc)
        return ProbeResult(tool, args, f"the probe failed to run ({type(exc).__name__})")

    return ProbeResult(tool, args, f"no such tool {tool!r}; available: {', '.join(TOOL_NAMES)}")
