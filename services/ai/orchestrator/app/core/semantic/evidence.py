"""
The evidence a semantic reading has to answer to: what the numbers are, what the name says, and
what anyone has claimed about it from outside.

Everything here is deterministic and cheap — one or two SQL aggregates per target, no model call.
That ordering is the whole performance strategy: a 120B parameter model is expensive relative to a
Postgres aggregate, so the aggregate runs first, unconditionally, and the model is asked to reason
only over a bundle that is already dense with facts. A great many targets never need a second
round-trip at all, because the first bundle already settles them.

Three kinds of evidence are gathered, and they are kept apart on purpose:

  * OBSERVED — the distribution. Authoritative about what the values ARE, silent about what they
    MEAN. It is the referee: `SemanticInterpretation.contradicts_observation` checks every reading
    against this and no amount of model confidence overrides it.
  * NAME — the identifier a human chose. Strong evidence about intent, and routinely wrong about
    encoding. `Days with Appointments` means exactly what it says and is stored as a fraction.
  * DOCUMENTED — outside claims: a metric catalogue, a column's recorded `unit`/`semantic_label`,
    the dataset's own classification. Claims, not facts. `metric_catalog` is consumed HERE, as one
    voice among several, rather than being allowed to assign a unit by itself — the demotion is
    deliberate and is the difference between a dictionary lookup and a reasoning system.

The contradiction between those three is not a problem to be smoothed over; it is the most
informative thing in the bundle, and `contradiction_hints` names it explicitly so the reasoner
cannot fail to notice.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Float, Numeric, and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metric_catalog import CATALOGUE_PATH_ENV, load_catalogue, resolve
from app.core.semantic.interpretation import (
    EVIDENCE_CONTEXT,
    EVIDENCE_DATA,
    EVIDENCE_DOCUMENTATION,
    EVIDENCE_NAME,
    EvidenceItem,
    ObservedShape,
)
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow

logger = logging.getLogger("hiva.core.semantic.evidence")

_NUMERIC_PATTERN = r"^-?\d+(\.\d+)?([eE][-+]?\d+)?$"

MAX_SIBLINGS = 12
"""Related metric names shown alongside the target. A metric rarely means anything on its own —
`Percentage of Time in System - Ambulatory` is interpretable partly because `Time in System per
Day` exists beside it — but a full 385-name vocabulary in the prompt is noise, not context."""

_QUANTILES = (0.05, 0.25, 0.75, 0.95)


@dataclass(frozen=True)
class EvidenceBundle:
    """Everything known about one target before any reasoning happens."""

    dataset_id: str
    target: str
    target_kind: str
    observed: ObservedShape
    name_evidence: tuple[EvidenceItem, ...] = ()
    data_evidence: tuple[EvidenceItem, ...] = ()
    documentation: tuple[EvidenceItem, ...] = ()
    structure: tuple[EvidenceItem, ...] = ()
    siblings: tuple[str, ...] = ()
    peers: tuple[str, ...] = ()
    """Ambient vocabulary — see `peer_sample`. Kept separate from `siblings` because they carry
    different weight: a sibling shares words with the target, a peer only shares a dataset."""
    documentation_verdict: Any = None
    """The catalogue's claim, checked against the distribution — see `check_documentation`.
    Typed loosely to keep this module free of an import cycle through `dataset_profile`."""
    auto_findings: tuple[Any, ...] = ()
    """Probes run WITHOUT being asked for, because a detected tension made one obviously worth
    running. See `_worth_testing_for_a_denominator`. Typed loosely to keep this module free of a
    dependency on `probes`, which imports back into it."""
    dataset_context: str = ""
    question: str = ""
    prior: str = ""
    """A previously stored interpretation, restated. Present so the reasoner can REVISE rather
    than re-derive — and so a revision is a considered disagreement with a specific earlier claim
    rather than an accident of sampling."""

    def contradiction_hints(self) -> tuple[str, ...]:
        return contradiction_hints_for(self.target, self.observed, self.documentation)

    def as_prompt_context(self) -> str:
        """The bundle, rendered for a model. Compact by construction — this is the hot path's
        token budget, and a bundle that dumps rows would defeat the point of computing statistics
        in the first place."""
        lines = [
            f"DATASET: {self.dataset_context}",
            f"TARGET: {self.target}   (a {self.target_kind})",
            "",
            "OBSERVED DISTRIBUTION (computed over every row; this is fact, not claim):",
            f"  {self.observed.summary()}",
        ]
        if self.observed.quantiles:
            quant = ", ".join(f"{k}={v:.6g}" for k, v in sorted(self.observed.quantiles.items()))
            lines.append(f"  quantiles: {quant}")

        for label, items in (
            ("NAME EVIDENCE", self.name_evidence),
            ("DATA EVIDENCE", self.data_evidence),
            ("DOCUMENTATION (outside claims — may be wrong about THIS export)", self.documentation),
            ("CONTEXT (storage type and dataset kind; neither defines what this field means)", self.structure),
        ):
            if items:
                lines.append("")
                lines.append(f"{label}:")
                lines.extend(f"  - {i.statement}" + (f"  [{i.source}]" if i.source else "") for i in items)

        if self.siblings:
            lines += ["", "CLOSELY RELATED FIELDS (they share words with the target — which can "
                          "mislead as easily as it can help):", "  " + "; ".join(self.siblings)]
        if self.peers:
            lines += ["", "OTHER FIELDS IN THIS DATASET (what kind of data this is):",
                      "  " + "; ".join(self.peers)]

        hints = self.contradiction_hints()
        if hints:
            lines += ["", "TENSIONS DETECTED (investigate these; do not assume either side):"]
            lines.extend(f"  - {h}" for h in hints)

        if self.auto_findings:
            lines += ["", "INVESTIGATION ALREADY RUN FOR YOU (real measurements, not guesses):"]
            lines.extend(f"  - {f.line()}" for f in self.auto_findings)

        if self.prior:
            lines += ["", "PREVIOUSLY CONCLUDED (revise it if this evidence warrants):", f"  {self.prior}"]
        if self.question:
            lines += ["", f"THE USER'S QUESTION (context only — do not let it bias the reading): {self.question}"]
        return "\n".join(lines)


# --- gathering ------------------------------------------------------------------------------


_COUNTING_WORDS = (
    "count", "number", "days", "visits", "messages", "notes", "orders", "appointments",
    "patients", "users", "items", "units", "total",
)
"""Words whose plain English meaning is "a whole number of discrete things".

This is a lexicon and lexicons are exactly what this package refuses to reason FROM, so its scope
is worth being precise about: it never assigns a meaning, it only decides whether to raise a
QUESTION for the reasoner. A word missing from this list costs a hint the model would probably have
noticed anyway from the name it is shown in full; a word wrongly on it costs a hint the model is
free to dismiss. Neither can produce a conclusion, which is why a short imperfect list is
acceptable here and would not be anywhere else."""


def contradiction_hints_for(
    target: str, observed: ObservedShape, documentation: tuple[EvidenceItem, ...] = (),
) -> tuple[str, ...]:
    """Tensions worth stating outright, computed from the evidence rather than noticed by luck.

    Only structural tensions are listed — a name promising whole things over fractional data, a
    documented scale the distribution refuses. These are prompts to investigate, never conclusions:
    a hint that turns out to be explainable is exactly the case where an interpretation should come
    back `resolved`, and the most interesting ones do."""
    hints: list[str] = []
    if observed.count == 0:
        return ()

    name = target.lower()
    maximum = observed.maximum or 0
    if (
        any(re.search(rf"\b{w}\b", name) for w in _COUNTING_WORDS)
        and observed.integral_fraction < 0.95
        and maximum <= 1.0
    ):
        hints.append(
            f"the name reads as a count of whole things, but no value exceeds {maximum:.6g} and "
            f"only {observed.integral_fraction:.0%} of values are whole numbers — a count stored as "
            "a fraction of some fixed total would look exactly like this"
        )
    if "percent" in name or "%" in name:
        if maximum <= 1.0:
            hints.append(
                f"the name says percentage, but values never exceed {maximum:.6g} — this is stored "
                "0–1, not 0–100"
            )
        elif maximum > 100.0:
            hints.append(f"the name says percentage, but values reach {maximum:.6g}, above 100")
    for doc in documentation:
        if "percentage" in doc.statement.lower() and maximum <= 1.0:
            hints.append(
                f"documentation claims a percentage ({doc.source or 'source unnamed'}), which the "
                "observed 0–1 range contradicts"
            )
    if observed.entity_coverage is not None and observed.entity_coverage < 30:
        hints.append(
            f"only {observed.entity_coverage} entities carry this metric at all — any reading "
            "formed from it rests on thin evidence"
        )
    if observed.distinct == 1:
        hints.append("every value is identical, so the distribution carries no information")
    return tuple(dict.fromkeys(hints))


def _metric_filter(dataset: StructuredDataset, target: str, target_kind: str):
    """The WHERE fragment and value expression for either dataset shape.

    Long-format and wide-format differ only in where the numbers live, so isolating that here keeps
    every statistic below shape-agnostic rather than duplicated per shape."""
    if target_kind == "metric" and dataset.metric_name_column and dataset.metric_value_column:
        value = StructuredDatasetRow.row_data[dataset.metric_value_column].astext
        where = StructuredDatasetRow.row_data[dataset.metric_name_column].astext == target
        return value, where
    value = StructuredDatasetRow.row_data[target].astext
    return value, None


async def observe(
    session: AsyncSession,
    dataset: StructuredDataset,
    target: str,
    *,
    target_kind: str = "metric",
    entity_column: str | None = None,
) -> ObservedShape:
    """One statement, every statistic. Six aggregates plus four quantiles in a single pass.

    Percentile and count aggregates are combined rather than issued separately because the scan
    dominates the cost — on 151k rows this measures at well under a tenth of a second, which is
    what makes it affordable to run before every model call rather than as an opt-in step."""
    value, metric_where = _metric_filter(dataset, target, target_kind)
    numeric = func.cast(func.nullif(value, ""), Numeric)
    looks_numeric = func.nullif(value, "").op("~")(_NUMERIC_PATTERN)

    conditions = [StructuredDatasetRow.dataset_id == dataset.dataset_id, looks_numeric]
    if metric_where is not None:
        conditions.append(metric_where)

    columns = [
        func.count().label("count"),
        func.min(numeric).label("minimum"),
        func.max(numeric).label("maximum"),
        func.avg(numeric).label("mean"),
        func.percentile_cont(0.5).within_group(numeric.asc()).label("median"),
        func.count(func.distinct(numeric)).label("distinct"),
        func.count().filter(numeric == func.trunc(numeric)).label("integral"),
        func.count().filter(numeric == 0).label("zeros"),
        func.count().filter(numeric == 1).label("ones"),
    ]
    columns += [
        func.percentile_cont(q).within_group(numeric.asc()).label(f"q{int(q * 100):02d}")
        for q in _QUANTILES
    ]
    if entity_column:
        columns.append(
            func.count(func.distinct(StructuredDatasetRow.row_data[entity_column].astext)).label("entities")
        )

    row = (await session.execute(select(*columns).where(and_(*conditions)))).one_or_none()
    if row is None or not row.count:
        return ObservedShape()

    total = float(row.count)
    return ObservedShape(
        count=int(row.count),
        minimum=_f(row.minimum),
        maximum=_f(row.maximum),
        median=_f(row.median),
        mean=_f(row.mean),
        distinct=int(row.distinct or 0),
        integral_fraction=(row.integral or 0) / total,
        zero_fraction=(row.zeros or 0) / total,
        at_one_fraction=(row.ones or 0) / total,
        quantiles={
            f"p{int(q * 100):02d}": _f(getattr(row, f"q{int(q * 100):02d}")) or 0.0 for q in _QUANTILES
        },
        entity_coverage=int(row.entities) if entity_column and row.entities is not None else None,
    )


def name_evidence(target: str) -> tuple[EvidenceItem, ...]:
    """What the identifier itself asserts — stated as an assertion, never accepted as one.

    Kept deliberately thin. The temptation is to grow this into a lexicon that maps words to
    concepts, at which point the system is a dictionary again and cannot handle a word nobody
    listed. So it reports the name's structure and lets the reasoner — which knows what English
    words mean far better than any table here could — do the reading."""
    items = [EvidenceItem(kind=EVIDENCE_NAME, statement=f"the field is named {target!r}")]
    # Compound names carry a real signal about denominators: the "per X" suffix is the difference
    # between a total and a rate, and it is structural rather than lexical.
    per = re.search(r"\bper\s+([A-Za-z][\w\s-]*)$", target, re.IGNORECASE)
    if per:
        items.append(EvidenceItem(
            kind=EVIDENCE_NAME,
            statement=f"the name ends in 'per {per.group(1).strip()}', which asserts a rate whose "
                      f"denominator is {per.group(1).strip()!r}",
        ))
    trailing = re.search(r"\s[-–]\s(.+)$", target)
    if trailing:
        items.append(EvidenceItem(
            kind=EVIDENCE_NAME,
            statement=f"the name is qualified by {trailing.group(1).strip()!r}, suggesting this is "
                      "one breakdown of a broader measure",
        ))
    return tuple(items)


def data_evidence(observed: ObservedShape) -> tuple[EvidenceItem, ...]:
    """The distribution's own testimony, phrased as findings rather than as a classification.

    This is what `dataset_profile.infer_metric_kind` used to turn into a single verdict. Demoting
    it to evidence is the point: "bounded within [0,1]" is a fact, "is a proportion" is a
    conclusion, and the ladder skipped the step between them where the interesting cases live."""
    if observed.count == 0:
        return ()
    items: list[EvidenceItem] = []
    lo, hi = observed.minimum, observed.maximum

    if lo is not None and hi is not None:
        if lo >= 0.0 and hi <= 1.0:
            items.append(EvidenceItem(
                kind=EVIDENCE_DATA,
                statement=f"every value lies within [0, 1] (min {lo:.6g}, max {hi:.6g}) — "
                          "consistent with a fraction, a share, or a normalized count",
            ))
        elif lo >= 0.0 and hi <= 100.0:
            items.append(EvidenceItem(
                kind=EVIDENCE_DATA,
                statement=f"values span {lo:.6g}–{hi:.6g}, within [0, 100]",
            ))
        if lo < 0:
            items.append(EvidenceItem(
                kind=EVIDENCE_DATA,
                statement=f"values go negative (min {lo:.6g}), ruling out any count or duration",
            ))
    if observed.integral_fraction >= 0.999 and observed.distinct > 2:
        items.append(EvidenceItem(
            kind=EVIDENCE_DATA, statement="every value is a whole number",
        ))
    elif observed.integral_fraction < 0.05 and observed.distinct > 2:
        items.append(EvidenceItem(
            kind=EVIDENCE_DATA,
            statement=f"almost nothing is a whole number ({observed.integral_fraction:.0%}), so "
                      "the stored quantity is continuous or normalized rather than a raw tally",
        ))
    if observed.zero_fraction > 0.25:
        items.append(EvidenceItem(
            kind=EVIDENCE_DATA,
            statement=f"{observed.zero_fraction:.0%} of values are exactly 0 — either the activity "
                      "is genuinely absent for most entities, or absence is recorded as zero",
        ))
    if observed.at_one_fraction > 0.1:
        items.append(EvidenceItem(
            kind=EVIDENCE_DATA,
            statement=f"{observed.at_one_fraction:.0%} of values are exactly 1, a spike at the "
                      "upper bound typical of a saturated share",
        ))
    if observed.distinct <= 2 and observed.count > 10:
        items.append(EvidenceItem(
            kind=EVIDENCE_DATA,
            statement=f"only {observed.distinct} distinct value(s) across {observed.count} rows — "
                      "this may be a flag rather than a measurement",
        ))
    return tuple(items)


def documentation_evidence(
    target: str,
    *,
    column: StructuredDatasetColumn | None = None,
    dataset: StructuredDataset | None = None,
) -> tuple[EvidenceItem, ...]:
    """Outside claims about this target, gathered from every source that has one.

    `metric_catalog` appears here and ONLY here. It used to decide the unit; now it testifies and
    can be overruled by the distribution, which is the correct relationship between a document and
    the data it describes. Its own `reconcile` still guards the deterministic fallback path in
    `dataset_profile`, so nothing is lost when the reasoner is unavailable."""
    items: list[EvidenceItem] = []

    definition = resolve(target, load_catalogue(os.environ.get(CATALOGUE_PATH_ENV)))
    if definition is not None:
        items.append(EvidenceItem(
            kind=EVIDENCE_DOCUMENTATION,
            statement=f"a metric catalogue defines this as measured in {definition.unit!r} "
                      f"(family: {definition.family})"
                      + (f", and expects a {definition.expects}" if definition.expects else ""),
            source=definition.source,
        ))
    if column is not None:
        if column.unit:
            items.append(EvidenceItem(
                kind=EVIDENCE_DOCUMENTATION,
                statement=f"the column records a unit of {column.unit!r}",
                source="ingestion metadata",
            ))
        # A label that is the column's own name with different capitalisation or punctuation
        # ("widgets" -> "Widgets") is what ingestion produces when it had nothing to add. Counting
        # it as documentation made every ordinary CSV column look documented, which in turn let a
        # model's unsupported reading inherit DOCUMENTED provenance on a dataset where nothing had
        # documented anything.
        if column.semantic_label and _normalize(column.semantic_label) != _normalize(target):
            items.append(EvidenceItem(
                kind=EVIDENCE_DOCUMENTATION,
                statement=f"the column is labelled {column.semantic_label!r}",
                source="ingestion metadata",
            ))
    return tuple(items)


def structural_evidence(
    column: StructuredDatasetColumn | None, dataset: StructuredDataset | None = None,
) -> tuple[EvidenceItem, ...]:
    """How the field is stored, and what kind of dataset it sits in — deliberately NOT documentation.

    Both used to live in `documentation_evidence`, and both were wrong there for the same reason:
    neither is a claim about what THIS FIELD means. `documentation` is what grants a reading
    DOCUMENTED provenance, which is a large part of how a reader decides whether to believe a
    sentence — so admitting a storage type ('integer') and a dataset-level guess ('hr_staffing')
    meant every plain CSV column looked documented and nothing was.

    They are still worth showing. A physical type is context the prompt explicitly teaches the model
    to discount, and stating it makes that lesson concrete rather than abstract."""
    items: list[EvidenceItem] = []
    if column is not None:
        items.append(EvidenceItem(
            kind=EVIDENCE_CONTEXT,
            statement=f"stored as {column.inferred_type!r}; PHI classification "
                      f"{column.classification!r}",
            source="ingestion metadata",
        ))
    # "other" is `report_classification`'s honest fallback rather than a finding.
    if dataset is not None and dataset.report_type and dataset.report_type != "other":
        items.append(EvidenceItem(
            kind=EVIDENCE_CONTEXT,
            statement=f"the dataset as a whole was classified as {dataset.report_type!r} — context "
                      "for the field, not a definition of it",
            source="ingestion metadata",
        ))
    return tuple(items)


def check_documentation(target: str, observed: ObservedShape):
    """Test the catalogue's claim about this field against the field's own distribution.

    Reuses `metric_catalog.reconcile` rather than restating its rules — that function already
    encodes "a declared unit applies only when the numbers agree", and two implementations of one
    rule is how the stricter of them eventually gets forgotten. The adapter exists because
    `reconcile` was written against `MetricProfile`; the check it performs needs only a name and a
    range, both of which an `ObservedShape` has.

    Returns None when nothing documents the field. Otherwise a `Reconciliation` whose `.agrees`
    says whether the document survives contact with the data — and, crucially, whose `.conflict`
    survives to be REPORTED when it does not. Left to itself the model simply dropped a refuted
    catalogue claim: it read the field correctly as a 0–1 proportion and never mentioned that a
    document had said otherwise. Getting the right answer while discarding the disagreement is the
    silent-classification failure the design is meant to prevent, so this makes the disagreement a
    deterministic output rather than something the model may or may not volunteer."""
    from app.core.dataset_profile import MetricProfile  # local: dataset_profile imports upward
    from app.core.metric_catalog import reconcile

    if observed.count == 0:
        return None
    catalogue = load_catalogue(os.environ.get(CATALOGUE_PATH_ENV))
    if resolve(target, catalogue) is None:
        return None
    return reconcile(
        MetricProfile(
            name=target, count=observed.count,
            minimum=observed.minimum if observed.minimum is not None else 0.0,
            maximum=observed.maximum if observed.maximum is not None else 0.0,
            median=observed.median if observed.median is not None else 0.0,
            kind="",
        ),
        catalogue,
    )


MAX_PEERS = 14
"""How many other field names to show as ambient context when close siblings do not settle it."""


def peer_sample(target: str, vocabulary: list[str], *, limit: int = MAX_PEERS) -> tuple[str, ...]:
    """An evenly-spread sample of the rest of the dataset's vocabulary — what KIND of data this is.

    Exists because `siblings_of` fails in both directions on short opaque names, measured on a real
    DHIS2 export:

      * `IPV 1`, `Men A`, `BCG` and `Rota3` each returned NO siblings, because token overlap has
        nothing to match on a three-letter code. The model was asked to interpret them with no peer
        context whatsoever, and read `IPV 1` as "Intimate Partner Violence" and `Men A` as "men
        receiving service A". Both sit in an unmistakable childhood immunization schedule.
      * `Yellow Fever` returned "Persons presenting with fever" and "Persons presenting with fever
        and tested by RDT" — malaria surveillance, pulled in by the word "fever". Worse than
        nothing, because it points away from the answer.

    A stride-spread sample of the whole vocabulary fixes both: seen beside `OPV 1`, `Penta. 3`,
    `Measles 2` and `Fully Immunized < 1 year`, `IPV 1` is obviously a vaccine dose. Deterministic
    stride rather than random or alphabetical, the same technique `sample_dataset_rows` already uses
    — the head of an alphabetical list is not a sample of anything."""
    others = [name for name in vocabulary if name != target]
    if len(others) <= limit:
        return tuple(others)
    stride = len(others) / limit
    return tuple(others[int(i * stride)] for i in range(limit))


def siblings_of(target: str, vocabulary: list[str], *, limit: int = MAX_SIBLINGS) -> tuple[str, ...]:
    """Names sharing a word with the target, most-shared first.

    Family context resolves cases nothing about the target alone can. A field called `Level 4
    (99214)` is opaque; seen beside `Level 1`…`Level 5` all bounded 0–1 and summing to one per
    entity, it is obviously a share of visits by billing level. Pure token overlap, no model call —
    this runs on every interpretation."""
    target_tokens = _tokens(target)
    if not target_tokens:
        return ()
    scored: list[tuple[int, str]] = []
    for name in vocabulary:
        if name == target:
            continue
        shared = len(target_tokens & _tokens(name))
        if shared:
            scored.append((-shared, name))
    scored.sort()
    return tuple(name for _, name in scored[:limit])


def _tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", text.lower()) if len(t) > 2}


def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def _f(value: Any) -> float | None:
    return None if value is None else float(value)


def _worth_testing_for_a_denominator(observed: ObservedShape) -> bool:
    """Whether to measure this metric's granularity before asking the model anything.

    Run pre-emptively rather than on request, and the reason is measured rather than aesthetic. Left
    to ask for the probe itself, the model instead INFERRED a denominator of 28 by eye from the
    reported minimum of 0.0357143 — arriving at the right answer, reporting it as "test_denominator
    identified denominator 28", and having run no tool at all. Three summary statistics cannot
    establish that 1,147 values are multiples of 1/28; that claim needed a measurement, and a
    measurement is what this makes sure exists.

    The trigger is structural and domain-blind: values that are not whole numbers, and enough
    distinct ones that a shared denominator would mean something. Cost is one indexed scan bounded
    at 500 distinct values, so a false trigger is far cheaper than a fabricated finding."""
    return (
        observed.count > 0
        and observed.integral_fraction < 0.95
        and observed.distinct >= 6
    )


async def gather(
    session: AsyncSession,
    dataset: StructuredDataset,
    target: str,
    *,
    target_kind: str = "metric",
    columns: list[StructuredDatasetColumn] | None = None,
    vocabulary: list[str] | None = None,
    entity_column: str | None = None,
    dataset_context: str = "",
    question: str = "",
    prior: str = "",
) -> EvidenceBundle:
    """The full bundle for one target. Two database round-trips at most, no model call."""
    observed = await observe(
        session, dataset, target, target_kind=target_kind, entity_column=entity_column
    )
    column = None
    if columns:
        column = next((c for c in columns if c.column_name == target), None)

    auto: tuple[Any, ...] = ()
    if _worth_testing_for_a_denominator(observed):
        from app.core.semantic import probes  # local: probes imports this module back

        auto = (await probes.test_denominator(session, dataset, target, target_kind=target_kind),)

    return EvidenceBundle(
        dataset_id=str(dataset.dataset_id),
        target=target,
        target_kind=target_kind,
        observed=observed,
        name_evidence=name_evidence(target),
        data_evidence=data_evidence(observed),
        documentation=documentation_evidence(target, column=column, dataset=dataset),
        documentation_verdict=check_documentation(target, observed),
        structure=structural_evidence(column, dataset),
        siblings=siblings_of(target, vocabulary or []),
        peers=peer_sample(target, vocabulary or []),
        auto_findings=auto,
        dataset_context=dataset_context,
        question=question,
        prior=prior,
    )
