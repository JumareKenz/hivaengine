"""
What a field or metric *means*, as a revisable belief rather than a label.

The type this replaces is `dataset_profile.infer_metric_kind` — a five-branch ladder over min/max/
integrality that returns one string and offers no way to be wrong. It is right often enough to be
dangerous: `Days with Appointments` runs 0.035714–0.785714, so the ladder calls it a proportion,
and a proportion is not what it is. Every value in that metric is an exact multiple of 1/28. It is
a count of days out of a 28-day window, stored normalized. The name was never wrong; the encoding
was. No ladder recovers that, because recovering it requires forming a hypothesis about the
denominator and then testing it against the data.

So an interpretation here carries what a belief carries and a label cannot:

  * the current best reading, and the alternatives that are still live;
  * the evidence for it and the evidence against it, separately — a reading with contradicting
    evidence attached is a different object from one without, and collapsing them loses exactly
    the information a reader needs;
  * where each piece came from (observed / documented / inferred / user-confirmed / validated);
  * a status that is allowed to be `unresolved`, because some contradictions the available
    evidence genuinely cannot settle and saying so is the correct output;
  * the raw observed shape, untouched, so the belief can always be re-checked against the numbers.

Two rules are enforced structurally rather than by convention:

RAW IS NEVER MUTATED. `observed` holds what Postgres returned. `present()` produces display text
*alongside* the raw number, never instead of it. A metric interpreted as a fraction still reports
0.6567; it gains "(65.67% expressed as a percentage)" and does not become 65.67. The semantic layer
decides what a number means; it has no authority over what the number is.

THE DATA IS THE REFEREE. A reading claims a scale; `contradicts_observation()` checks that claim
against the distribution it is a claim about, and a refuted claim cannot be promoted to `resolved`
no matter how confident the reasoner was. This is the generalization of `metric_catalog.reconcile`,
which applied the same discipline to one vendor's unit claim.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from typing import Any

# --- Concepts -------------------------------------------------------------------------------
#
# An OPEN vocabulary, deliberately. These are not the set of things a metric is allowed to be —
# a reasoner encountering a concept nobody here anticipated must be able to say so, and it can:
# any string is accepted as a concept. What membership in this set buys is extra DETERMINISTIC
# checking, because these are the concepts whose arithmetic is known. `duration` may be summed;
# `proportion` may not. An unrecognized concept simply gets fewer automatic checks and is reported
# as-is, which is the honest outcome — not a forced cast into the nearest familiar box.

CONCEPT_PROPORTION = "proportion"
CONCEPT_PERCENTAGE = "percentage"
CONCEPT_RATE = "rate"
CONCEPT_RATIO = "ratio"
CONCEPT_COUNT = "count"
CONCEPT_DURATION = "duration"
CONCEPT_CURRENCY = "currency"
CONCEPT_SCORE = "score"
CONCEPT_CATEGORY = "category"
CONCEPT_IDENTIFIER = "identifier"
CONCEPT_UNKNOWN = "unknown"

KNOWN_CONCEPTS = frozenset({
    CONCEPT_PROPORTION, CONCEPT_PERCENTAGE, CONCEPT_RATE, CONCEPT_RATIO, CONCEPT_COUNT,
    CONCEPT_DURATION, CONCEPT_CURRENCY, CONCEPT_SCORE, CONCEPT_CATEGORY, CONCEPT_IDENTIFIER,
})

NORMALIZED_CONCEPTS = frozenset({
    CONCEPT_PROPORTION, CONCEPT_PERCENTAGE, CONCEPT_RATE, CONCEPT_RATIO, CONCEPT_SCORE,
})
"""Concepts that are already per-something. Adding one entity's rate to another's answers no
question — the sum of 400 clinicians' "share of notes typed" is not a share of anything. This is
what `Coherence.for_aggregate` uses, and it is a property of the concept rather than of any
particular dataset, which is why it can be stated once here."""

EXTENSIVE_CONCEPTS = frozenset({CONCEPT_COUNT, CONCEPT_DURATION, CONCEPT_CURRENCY})
"""Concepts that genuinely add up across entities."""


# --- Scale ----------------------------------------------------------------------------------

SCALE_UNIT_INTERVAL = "unit_interval"
"""0–1. A share expressed as a fraction."""
SCALE_PERCENT = "percent"
"""0–100. The same share expressed out of a hundred."""
SCALE_ABSOLUTE = "absolute"
"""The number means what it says, in whatever unit the reading names."""
SCALE_NORMALIZED_COUNT = "normalized_count"
"""A count divided by a fixed denominator the reading identifies — the `Days with Appointments`
shape. Distinguished from `unit_interval` because it is recoverable: multiplying by the
denominator returns the original count, which `present()` does."""
SCALE_UNKNOWN = "unknown"


class Provenance(str, Enum):
    """Where a belief came from. Multiple values are normal — a well-founded interpretation is
    usually documented AND observed AND validated, and that combination is precisely what
    distinguishes it from one the reasoner talked itself into."""

    OBSERVED = "observed"
    """From the dataset's own numbers."""
    DOCUMENTED = "documented"
    """From a catalogue, data dictionary, or column metadata — an outside claim."""
    INFERRED = "inferred"
    """From the reasoner's own general knowledge, unsupported by either of the above."""
    INVESTIGATED = "investigated"
    """A probe was run specifically to test this reading."""
    USER_CONFIRMED = "user_confirmed"
    SYSTEM_VALIDATED = "system_validated"
    """A deterministic check confirmed the reading against the data after the fact."""


class Status(str, Enum):
    RESOLVED = "resolved"
    """Evidence converges and nothing live contradicts it."""
    PROBABLE = "probable"
    """One reading is clearly best, but tension remains or the evidence is thin."""
    UNCERTAIN = "uncertain"
    """Several readings remain genuinely live."""
    UNRESOLVED = "unresolved"
    """A contradiction the available evidence cannot settle. A real and useful answer — it tells
    the reader which question to go ask a human, instead of picking one and sounding sure."""


_TRUSTED_STATUSES = frozenset({Status.RESOLVED, Status.PROBABLE})

_SCALE_PRESERVING_AGGREGATES = frozenset({"avg", "median", "min", "max"})
"""Aggregates whose result lies in the same range as the values they read.

`sum` is the exception that matters: it is SUPPOSED to leave the range. `count`/`count_distinct`
never read the values at all. `stddev` is a spread rather than a value. Only these four can produce
a number that being outside the interpreted scale actually says something about."""


# --- Evidence -------------------------------------------------------------------------------

EVIDENCE_NAME = "name"
EVIDENCE_DATA = "data"
EVIDENCE_DOCUMENTATION = "documentation"
EVIDENCE_INVESTIGATION = "investigation"
EVIDENCE_CONTEXT = "context"
EVIDENCE_KNOWLEDGE = "knowledge"


@dataclass(frozen=True)
class EvidenceItem:
    kind: str
    statement: str
    source: str = ""

    def line(self) -> str:
        return f"[{self.kind}] {self.statement}" + (f" ({self.source})" if self.source else "")


@dataclass(frozen=True)
class Contradiction:
    """Two sources of evidence that cannot both be taken at face value.

    Represented rather than resolved-by-fiat, per the brief's hardest requirement. `resolution` is
    empty when the contradiction stands: an interpretation that says "the name says count, the data
    says fraction, and I could not determine which" is more useful than either horn asserted
    confidently."""

    between: tuple[str, str]
    description: str
    resolution: str = ""

    @property
    def resolved(self) -> bool:
        return bool(self.resolution)

    def line(self) -> str:
        left, right = self.between
        base = f"{left} vs {right}: {self.description}"
        return f"{base} → {self.resolution}" if self.resolution else f"{base} (unresolved)"


# --- Observation ----------------------------------------------------------------------------


@dataclass(frozen=True)
class ObservedShape:
    """What the numbers are. Never modified by anything in this module — the interpretation is a
    claim *about* this, and a claim that could silently edit its own subject would be unfalsifiable.
    """

    count: int = 0
    minimum: float | None = None
    maximum: float | None = None
    median: float | None = None
    mean: float | None = None
    distinct: int = 0
    integral_fraction: float = 0.0
    """Share of values that are whole numbers. 1.0 means every value is an integer."""
    zero_fraction: float = 0.0
    at_one_fraction: float = 0.0
    """Share of values exactly 1.0 — a spike here is the signature of a saturated share."""
    quantiles: dict[str, float] = field(default_factory=dict)
    entity_coverage: int | None = None
    """How many distinct entities carry this metric at all. 124 of this dataset's 385 metrics
    cover fewer than 30 clinicians, and a reading formed from four observations deserves to say so.
    """

    def summary(self) -> str:
        if self.count == 0:
            return "no numeric observations"
        parts = [
            f"n={self.count}",
            f"min={_num(self.minimum)}",
            f"median={_num(self.median)}",
            f"max={_num(self.maximum)}",
            f"{self.distinct} distinct",
        ]
        if self.integral_fraction >= 0.999:
            parts.append("all values are whole numbers")
        elif self.integral_fraction > 0:
            parts.append(f"{self.integral_fraction:.0%} whole numbers")
        if self.zero_fraction:
            parts.append(f"{self.zero_fraction:.0%} exactly 0")
        if self.at_one_fraction:
            parts.append(f"{self.at_one_fraction:.0%} exactly 1")
        if self.entity_coverage is not None:
            parts.append(f"covers {self.entity_coverage} entities")
        return "; ".join(parts)


# --- Reading --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Reading:
    """One candidate answer to "what is this?".

    `confidence` is the reasoner's own, before any deterministic check. `SemanticInterpretation`
    downgrades status — never silently rewrites this number — when the data refutes the reading, so
    a reader can always see that the reasoner was confident and wrong."""

    label: str
    concept: str = CONCEPT_UNKNOWN
    unit: str = ""
    scale: str = SCALE_UNKNOWN
    denominator: float | None = None
    """For `normalized_count`: the divisor that returns the original count. Only ever set by an
    investigation that actually measured it."""
    confidence: float = 0.0
    rationale: str = ""

    @property
    def known_concept(self) -> bool:
        return self.concept in KNOWN_CONCEPTS

    def expected_range(self) -> tuple[float, float] | None:
        """The interval this reading commits itself to, or None if it commits to nothing.

        Deliberately derived from `scale` rather than `concept`: a percentage stored 0–1 is
        common enough that this dataset contains several, and it is the storage scale — not the
        concept — that a computed result must fall inside."""
        if self.scale in (SCALE_UNIT_INTERVAL, SCALE_NORMALIZED_COUNT):
            return (0.0, 1.0)
        if self.scale == SCALE_PERCENT:
            return (0.0, 100.0)
        return None

    def describe(self) -> str:
        bits = [self.label]
        if self.unit:
            bits.append(f"measured in {self.unit}")
        elif self.concept != CONCEPT_UNKNOWN:
            bits.append(f"a {self.concept}")
        if self.scale == SCALE_NORMALIZED_COUNT and self.denominator:
            bits.append(
                f"stored as a fraction of {_num(self.denominator)} — multiply by "
                f"{_num(self.denominator)} for the count itself"
            )
        elif self.scale == SCALE_UNIT_INTERVAL:
            bits.append("stored 0–1")
        elif self.scale == SCALE_PERCENT:
            bits.append("stored 0–100")
        return ", ".join(bits)


# --- Coherence ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Coherence:
    """The verdict of a semantic check on an operation or a result.

    `blocking` is reserved for operations that cannot be given any true reading — not merely
    questionable ones. A caller asking for the sum of a set of proportions has asked for something
    with no meaning, but the honest response is to compute it and say why it is uninterpretable,
    not to refuse work the analyst may have good reason to want. Refusal is for the case where any
    number returned would itself be a false claim."""

    ok: bool
    note: str = ""
    blocking: bool = False

    @staticmethod
    def fine() -> "Coherence":
        return Coherence(ok=True)


# --- The interpretation ---------------------------------------------------------------------


@dataclass(frozen=True)
class SemanticInterpretation:
    dataset_id: str
    target: str
    target_kind: str = "metric"
    """"metric" (a value of a long-format metric-name column) or "column"."""

    reading: Reading = field(default_factory=lambda: Reading(label="", confidence=0.0))
    alternatives: tuple[Reading, ...] = ()
    supporting: tuple[EvidenceItem, ...] = ()
    contradicting: tuple[EvidenceItem, ...] = ()
    contradictions: tuple[Contradiction, ...] = ()
    status: Status = Status.UNCERTAIN
    provenance: tuple[Provenance, ...] = ()
    investigations: tuple[str, ...] = ()
    observed: ObservedShape = field(default_factory=ObservedShape)
    version: int = 1
    revised_from: str = ""
    """The previous reading's label, when this interpretation replaced one. Kept so a revision is
    visible as a revision rather than as a fact that was always there."""
    revision_reason: str = ""
    model: str = ""

    # -- trust ------------------------------------------------------------------------------

    @property
    def trusted(self) -> bool:
        """Whether downstream code may act on this reading rather than merely report it.

        Only `resolved`/`probable` qualify, and only with a live reading. `uncertain` and
        `unresolved` are still worth showing a human — they are the honest state of the evidence —
        but they must not silently steer a query plan or rescale a displayed number."""
        return self.status in _TRUSTED_STATUSES and bool(self.reading.label)

    @property
    def open_contradictions(self) -> tuple[Contradiction, ...]:
        return tuple(c for c in self.contradictions if not c.resolved)

    # -- the data is the referee ------------------------------------------------------------

    def contradicts_observation(self) -> str:
        """Whether the current reading is refuted by the distribution it describes.

        This is the check that keeps the reasoner honest, and it runs after every LLM call. It is
        the generalization of `metric_catalog.reconcile`: there, one vendor claim was compared to
        min/max; here, any reading's own committed range is compared to the values it claims to
        describe. A reading that fails this cannot be `resolved` — see `settled()`."""
        span = self.reading.expected_range()
        if span is None or self.observed.count == 0:
            return ""
        low, high = span
        if self.observed.maximum is not None and self.observed.maximum > high * (1 + 1e-9):
            return (
                f"the reading implies values within {_num(low)}–{_num(high)}, but they reach "
                f"{_num(self.observed.maximum)}"
            )
        if self.observed.minimum is not None and self.observed.minimum < low - 1e-9:
            return (
                f"the reading implies values within {_num(low)}–{_num(high)}, but they fall to "
                f"{_num(self.observed.minimum)}"
            )
        if (
            self.reading.scale == SCALE_NORMALIZED_COUNT
            and self.reading.denominator
            and self.observed.distinct > 1
        ):
            # A normalized count claims every value is k/N. That is checkable, and if it fails the
            # claim is simply false — this is the difference between "looks like a fraction" and
            # "is a count out of 28".
            #
            # Minimum and maximum only, and the omission is load-bearing: the median comes from
            # `percentile_cont`, which INTERPOLATES between the two middle values on an even-sized
            # sample. Twenty values of k/28 have a median of 10.5/28, which is not a multiple of
            # 1/28 and never was one — checking it rejected correct denominators on every dataset
            # with an even row count. Min and max are always real observed values.
            n = self.reading.denominator
            for bound in (self.observed.minimum, self.observed.maximum):
                if bound is None:
                    continue
                scaled = bound * n
                if abs(scaled - round(scaled)) > 1e-4:
                    return (
                        f"the reading claims values are whole multiples of 1/{_num(n)}, but "
                        f"{_num(bound)} × {_num(n)} = {scaled:.6g} is not a whole number"
                    )
        return ""

    def settled(self) -> "SemanticInterpretation":
        """Apply the referee, then compute the status from the evidence.

        Called by the reasoner on every interpretation it produces, so no path exists by which a
        model's confidence alone promotes a reading the numbers refute."""
        conflict = self.contradicts_observation()
        if conflict:
            item = EvidenceItem(kind=EVIDENCE_DATA, statement=conflict, source="deterministic re-check")
            clash = Contradiction(
                between=("proposed reading", "observed distribution"), description=conflict
            )
            return replace(
                self,
                status=Status.UNRESOLVED,
                contradicting=(*self.contradicting, item),
                contradictions=(*self.contradictions, clash),
                provenance=_with(self.provenance, Provenance.SYSTEM_VALIDATED),
            )
        return replace(self, status=self._computed_status())

    def _computed_status(self) -> Status:
        """Status as a function of the evidence, not as a word the model chose.

        The model's own status label is not reliable enough to gate anything. Measured on one target
        with identical evidence at temperature 0.0, the same reading came back labelled `resolved`
        on one call and `uncertain` on the next, while everything structured about it stayed put:
        confidence 0.97 vs 0.96, the same single alternative at 0.2, the same contradiction marked
        resolved both times. Since `status` is what `trusted` gates on — and `trusted` decides
        whether a reading is allowed to steer a query plan or rescale a displayed number — a coin
        flip there is a coin flip in the product.

        So the model supplies what only it can (the readings, the evidence, whether a contradiction
        is resolved) and this computes the one thing that has to be reproducible. Nothing is lost:
        every input below is a model judgement. What changes is that the same judgements always
        produce the same verdict.
        """
        if not self.reading.label:
            return Status.UNCERTAIN
        if self.open_contradictions:
            return Status.UNRESOLVED

        confidence = self.reading.confidence
        runner_up = max((a.confidence for a in self.alternatives), default=0.0)
        # A rival reading nearly as strong as the chosen one is the definition of an unsettled
        # question, however confident the winner sounded on its own.
        contested = runner_up >= confidence - 0.25
        corroborated = any(
            e.kind in (EVIDENCE_INVESTIGATION, EVIDENCE_DOCUMENTATION, EVIDENCE_DATA)
            for e in self.supporting
        )

        if confidence >= 0.75 and corroborated and not contested:
            return Status.RESOLVED
        if confidence >= 0.5 and not contested:
            return Status.PROBABLE
        return Status.UNCERTAIN

    def revised_to(self, other: "SemanticInterpretation", reason: str) -> "SemanticInterpretation":
        """`other`, marked as a revision of this one. Revision is a first-class transition here
        rather than an overwrite, because "it used to think X" is the thing a reader needs in order
        to trust that it changed its mind for a reason."""
        return replace(
            other,
            version=self.version + 1,
            revised_from=self.reading.label,
            revision_reason=reason,
        )

    # -- what downstream code asks it -------------------------------------------------------

    def for_aggregate(self, aggregate: str) -> Coherence:
        """Whether this operation means anything on this metric.

        Only opinions the concept actually licenses are offered. An unrecognized concept returns
        `fine()` — silence, not a guess. The one strong opinion is summing something already
        normalized per entity, which produces a number with no referent."""
        if not self.trusted:
            return Coherence.fine()
        op = aggregate.lower()
        concept = self.reading.concept
        if op == "sum" and concept in NORMALIZED_CONCEPTS:
            return Coherence(
                ok=False,
                note=(
                    f"Summing `{self.target}` adds up quantities that are each already relative to "
                    f"their own entity ({self.reading.describe()}), so the total does not measure "
                    "anything. The average or median answers the question a sum was probably "
                    "reaching for."
                ),
            )
        if op in ("sum", "avg", "median") and concept == CONCEPT_IDENTIFIER:
            return Coherence(
                ok=False,
                note=f"`{self.target}` reads as an identifier, so arithmetic over it has no meaning.",
                blocking=True,
            )
        return Coherence.fine()

    def for_result(self, value: float | None, aggregate: str = "") -> Coherence:
        """Whether a computed number is coherent with this reading.

        Catches the two failures the brief names: a value outside the interpreted scale (43.7 where
        the reading says 0–1), and a fractional result under a reading that says whole counts.
        Both are checks the reading itself makes possible — without one there is no expectation for
        a result to violate."""
        if value is None or not self.trusted:
            return Coherence.fine()

        span = self.reading.expected_range()
        # The range belongs to individual observations, so only aggregates that STAY in the
        # observations' own scale can violate it. A sum deliberately leaves it — adding 1,147
        # fractions to reach 373.5 is arithmetic working, not a scale violation — and flagging it
        # produced a false alarm on a correct answer, which is worse than not checking at all
        # because it teaches a reader to ignore the warning.
        if span is not None and aggregate.lower() in _SCALE_PRESERVING_AGGREGATES:
            low, high = span
            if not (low - 1e-9 <= value <= high * (1 + 1e-9)):
                return Coherence(
                    ok=False,
                    note=(
                        f"**This result is outside the interpreted scale.** `{self.target}` reads "
                        f"as {self.reading.describe()}, which puts it in {_num(low)}–{_num(high)}, "
                        f"but the computed value is {value:.6g}. Either the interpretation is "
                        "wrong or the query aggregated across something it should not have — "
                        "treat the number as unverified until that is settled."
                    ),
                )

        if (
            self.reading.concept == CONCEPT_COUNT
            # A `normalized_count` reading has ALREADY established that the stored values are
            # fractions, so a fractional result is the expected consequence of a reading the system
            # itself reached — warning about it restates the interpretation as if it were a
            # surprise, two lines below the interpretation.
            and self.reading.scale != SCALE_NORMALIZED_COUNT
            and aggregate.lower() in ("sum", "min", "max")
            and abs(value - round(value)) > 1e-6
        ):
            return Coherence(
                ok=False,
                note=(
                    f"`{self.target}` reads as a whole-number count, but this {aggregate} is "
                    f"{value:.6g} — a fraction. The stored values may be normalized rather than "
                    "raw counts."
                ),
            )
        return Coherence.fine()

    # -- presentation (raw is never replaced) ------------------------------------------------

    def present(self, value: float) -> str:
        """Display text for a raw value. RAW FIRST, ALWAYS.

        The rule this enforces is the brief's §6 and it is not stylistic: a system that quietly
        turns 0.79 into 79 has destroyed the only thing a reader could have used to catch it being
        wrong. Everything derived is additive and labelled."""
        raw = _num(value)
        if not self.trusted:
            return raw
        if self.reading.scale == SCALE_NORMALIZED_COUNT and self.reading.denominator:
            n = self.reading.denominator
            if 0.0 <= value <= 1.0:
                return f"{raw} (≈ {_num(value * n)} of {_num(n)})"
            # A total has left the per-entity scale, so "of 28" would be nonsense — 373.5 is not
            # 10,458 out of 28. The multiplier is still exactly what converts it back into whole
            # units, which is the useful half, so it is stated as a multiplication rather than as a
            # proportion.
            unit = f" {self.reading.unit}" if self.reading.unit else ""
            return f"{raw} (×{_num(n)} = {_num(value * n)}{unit} in total)"
        if self.reading.scale == SCALE_UNIT_INTERVAL:
            return f"{raw} ({value * 100:.4g}% expressed as a percentage)"
        return raw

    def statement(self) -> str:
        """The one-sentence account of this metric that goes into an answer.

        Replaces `MetricProfile.caveat()`, and the contract is the same: a real fact when one is
        established, an explicit absence when not, never a guess. What is new is that an unresolved
        contradiction is *stated* rather than flattened — the previous version could only say "no
        unit recorded", which is true but says nothing about the interesting case where the name and
        the numbers disagree."""
        head = f"`{self.target}`"
        if not self.reading.label:
            return (
                f"{head}: no interpretation was established — its values run "
                f"{_num(self.observed.minimum)}–{_num(self.observed.maximum)}. Report the number "
                "as-is rather than naming a unit the dataset does not state."
            )

        if self.status is Status.UNRESOLVED:
            clash = self.open_contradictions
            detail = clash[0].description if clash else self.contradicts_observation()
            return (
                f"{head} could not be interpreted with confidence: {detail}. Values run "
                f"{_num(self.observed.minimum)}–{_num(self.observed.maximum)}; the number is "
                "reported exactly as stored."
            )

        body = f"{head} is {self.reading.describe()}"
        qualifier = {
            Status.RESOLVED: "",
            Status.PROBABLE: " (probable — the evidence points this way but is not conclusive)",
            Status.UNCERTAIN: " (uncertain — other readings remain possible)",
        }.get(self.status, "")
        source = _provenance_phrase(self.provenance)
        line = f"{body}{qualifier}{source}."

        unresolved = self.open_contradictions
        if unresolved:
            line += f" Unresolved: {unresolved[0].description}."
        elif self.contradictions:
            line += f" {self.contradictions[0].line()}."
        return line

    # -- serialization ----------------------------------------------------------------------

    def to_payload(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "target_kind": self.target_kind,
            "reading": asdict(self.reading),
            "alternatives": [asdict(a) for a in self.alternatives],
            "supporting": [asdict(e) for e in self.supporting],
            "contradicting": [asdict(e) for e in self.contradicting],
            "contradictions": [
                {"between": list(c.between), "description": c.description, "resolution": c.resolution}
                for c in self.contradictions
            ],
            "status": self.status.value,
            "provenance": [p.value for p in self.provenance],
            "investigations": list(self.investigations),
            "observed": asdict(self.observed),
            "version": self.version,
            "revised_from": self.revised_from,
            "revision_reason": self.revision_reason,
            "model": self.model,
        }

    @classmethod
    def from_payload(cls, dataset_id: str, payload: dict[str, Any]) -> "SemanticInterpretation":
        """Tolerant by design: a payload written by an older version must degrade to a usable
        interpretation rather than raise, or one schema change silently empties the cache for
        every dataset at once."""
        def _reading(raw: dict[str, Any]) -> Reading:
            return Reading(
                label=str(raw.get("label", "")),
                concept=str(raw.get("concept", CONCEPT_UNKNOWN)),
                unit=str(raw.get("unit", "")),
                scale=str(raw.get("scale", SCALE_UNKNOWN)),
                denominator=raw.get("denominator"),
                confidence=float(raw.get("confidence", 0.0) or 0.0),
                rationale=str(raw.get("rationale", "")),
            )

        observed_raw = dict(payload.get("observed") or {})
        observed = ObservedShape(**{
            k: v for k, v in observed_raw.items() if k in ObservedShape.__dataclass_fields__
        })
        return cls(
            dataset_id=dataset_id,
            target=str(payload.get("target", "")),
            target_kind=str(payload.get("target_kind", "metric")),
            reading=_reading(dict(payload.get("reading") or {})),
            alternatives=tuple(_reading(dict(a)) for a in payload.get("alternatives") or []),
            supporting=tuple(
                EvidenceItem(kind=str(e.get("kind", "")), statement=str(e.get("statement", "")),
                             source=str(e.get("source", "")))
                for e in payload.get("supporting") or []
            ),
            contradicting=tuple(
                EvidenceItem(kind=str(e.get("kind", "")), statement=str(e.get("statement", "")),
                             source=str(e.get("source", "")))
                for e in payload.get("contradicting") or []
            ),
            contradictions=tuple(
                Contradiction(
                    between=tuple(c.get("between", ["", ""]))[:2],  # type: ignore[arg-type]
                    description=str(c.get("description", "")),
                    resolution=str(c.get("resolution", "")),
                )
                for c in payload.get("contradictions") or []
            ),
            status=_status(payload.get("status")),
            provenance=tuple(
                p for p in (_provenance(v) for v in payload.get("provenance") or []) if p is not None
            ),
            investigations=tuple(str(i) for i in payload.get("investigations") or []),
            observed=observed,
            version=int(payload.get("version", 1) or 1),
            revised_from=str(payload.get("revised_from", "")),
            revision_reason=str(payload.get("revision_reason", "")),
            model=str(payload.get("model", "")),
        )


def _status(value: Any) -> Status:
    try:
        return Status(str(value))
    except ValueError:
        return Status.UNCERTAIN


def _provenance(value: Any) -> Provenance | None:
    try:
        return Provenance(str(value))
    except ValueError:
        return None


def _with(existing: tuple[Provenance, ...], added: Provenance) -> tuple[Provenance, ...]:
    return existing if added in existing else (*existing, added)


_PROVENANCE_PHRASES = {
    Provenance.DOCUMENTED: "documented",
    Provenance.OBSERVED: "supported by its own distribution",
    Provenance.INVESTIGATED: "confirmed by investigation",
    Provenance.USER_CONFIRMED: "confirmed by a user",
    Provenance.INFERRED: "inferred, with no documentation to check it against",
}


def _provenance_phrase(provenance: tuple[Provenance, ...]) -> str:
    """Names how the reading was arrived at, because "documented and confirmed by investigation"
    and "inferred" deserve very different amounts of a reader's trust and the sentence otherwise
    reads identically."""
    named = [_PROVENANCE_PHRASES[p] for p in provenance if p in _PROVENANCE_PHRASES]
    if not named:
        return ""
    if len(named) == 1:
        return f" — {named[0]}"
    return f" — {', '.join(named[:-1])} and {named[-1]}"


def _num(value: float | None) -> str:
    if value is None:
        return "?"
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return f"{value:.6g}"
