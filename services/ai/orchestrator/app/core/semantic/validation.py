"""
Semantic validation — challenging an operation before it runs, and a number after it comes back.

The engine that computes is already correct: `tabular_query_engine` runs real parameterized SQL over
every matching row and `format_result` prints exactly what Postgres returned. Neither of them can be
wrong about arithmetic. What neither of them can do is notice that the arithmetic was meaningless —
that summing four hundred clinicians' shares produces a number with no referent, or that a result of
43.7 cannot possibly belong to a metric whose every value lies in [0, 1].

Those are semantic questions, and they only become answerable once something has established what
the metric is. That is the whole payoff of the interpretation layer: an expectation a result can
violate. Without one there is nothing to check against, which is why this file could not have been
written before the rest of the package.

Deliberately duck-typed on the plan: it takes an aggregate name and a metric label rather than
importing `ValidatedAggregation`, so the compute engine keeps no dependency on the semantic layer
and the direction of the arrow stays one-way.
"""

from __future__ import annotations

import logging

from app.core.semantic.interpretation import Coherence, SemanticInterpretation

logger = logging.getLogger("hiva.core.semantic.validation")


def critique_plan(aggregate: str, interpretation: SemanticInterpretation | None) -> Coherence:
    """Whether this operation means anything on this metric — asked BEFORE the query runs.

    Returns a warning far more often than a refusal, on purpose. An analyst who asks for the sum of
    a set of proportions has asked for something uninterpretable, but they may have a reason, and
    refusing work on the system's own semantic opinion would make the opinion a liability the first
    time it is wrong. The number is computed and the reason it is hard to read is stated with it.
    Refusal is reserved for the case where any number returned would itself assert something false.
    """
    if interpretation is None:
        return Coherence.fine()
    verdict = interpretation.for_aggregate(aggregate)
    if not verdict.ok:
        logger.info(
            "Semantic plan critique on %r (%s): %s",
            interpretation.target, aggregate, verdict.note,
        )
    return verdict


def critique_result(
    value: float | None,
    aggregate: str,
    interpretation: SemanticInterpretation | None,
) -> Coherence:
    """Whether the computed number is coherent with what the metric was understood to be.

    Catches both failures the brief names — a value outside the interpreted scale, and a fractional
    result under a reading that promised whole counts. A violation is reported rather than
    corrected: the interpretation might be the thing that is wrong, and silently rescaling a number
    to fit a belief about it is precisely the behaviour this layer exists to prevent."""
    if interpretation is None:
        return Coherence.fine()
    verdict = interpretation.for_result(value, aggregate)
    if not verdict.ok:
        logger.warning(
            "Semantic result critique on %r (%s = %r): %s",
            interpretation.target, aggregate, value, verdict.note,
        )
    return verdict


def annotate(
    answer: str,
    interpretation: SemanticInterpretation | None,
    *,
    plan_note: str = "",
    result_note: str = "",
) -> str:
    """Attach what was understood, and anything that failed to cohere, to a computed answer.

    Ordering is deliberate: the answer, then the semantic reading, then any warning. A warning
    printed above the number reads as a disclaimer people skim past; printed below a stated
    interpretation it reads as the specific consequence of that interpretation, which is what it is.
    """
    parts = [answer]
    if interpretation is not None and interpretation.reading.label:
        parts.append(f"ℹ️ {interpretation.statement()}")
    if plan_note:
        parts.append(f"⚠️ {plan_note}")
    if result_note:
        parts.append(f"⚠️ {result_note}")
    return "\n\n".join(p for p in parts if p)
