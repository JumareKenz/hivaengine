"""
The consolidation policy — how five domain verdicts become one revenue-integrity action.

Pure, deterministic, and documented here because the policy IS the product: a revenue-integrity
platform whose routing decisions can't be explained line-by-line is unusable in an audit. The
composite capability feeds this function the outputs of the claims.* capabilities it invoked
through the fabric; nothing here re-computes any domain logic.

Action vocabulary (ordered by precedence — first match wins):

    REJECT              a hard eligibility failure: the claim's enrollee was not covered
    RECOVER_OVERBILLING confirmed money above tariff — route to recovery/adjustment
    REVIEW              something is undetermined (data gaps, soft flags, low quality score,
                        or a sub-capability was unavailable) — route to a human
    APPROVE             every domain affirmatively clean

REVIEW rather than APPROVE is the fail-safe default: absence of evidence is never treated as
evidence of cleanliness.
"""

from typing import Any

from pydantic import BaseModel, Field

REVIEW_QUALITY_FLOOR = 60.0
"""Below a C-grade quality score the claim goes to review even when no single domain failed —
an accumulation of small defects is itself a signal. Matches scoring.py's grade bands."""


class DomainOutcome(BaseModel):
    """One composed capability's contribution, kept verbatim-traceable: `capability` names what
    was invoked, `output` is its untouched output, `error` its failure if it had one."""

    capability: str
    ok: bool
    output: dict[str, Any] | None = None
    error: str | None = None


class Assessment(BaseModel):
    action: str = Field(description="REJECT | RECOVER_OVERBILLING | REVIEW | APPROVE")
    degraded: bool = Field(
        default=False,
        description="True when a composed capability failed and its domain could not be "
        "assessed — the action is then at most REVIEW, never APPROVE.",
    )
    rationale: list[str] = Field(
        default_factory=list,
        description="Ordered, human-readable reasons the action was chosen — one line per "
        "contributing signal, each naming the source capability.",
    )


def assess(domains: dict[str, DomainOutcome]) -> Assessment:
    """`domains` is keyed by short domain name: eligibility, price_integrity, drug_safety,
    quality_score, financial_impact. Missing keys are treated as failed domains."""
    rationale: list[str] = []
    degraded = False

    def output_of(key: str) -> dict[str, Any] | None:
        outcome = domains.get(key)
        if outcome is None or not outcome.ok or outcome.output is None:
            return None
        return outcome.output

    for key, outcome in domains.items():
        if not outcome.ok:
            degraded = True
            rationale.append(f"{outcome.capability} was unavailable: {outcome.error}")

    # 1. Hard eligibility failure trumps everything.
    eligibility = output_of("eligibility")
    if eligibility is not None and eligibility.get("verdict") is False:
        rationale.append("claims.eligibility: enrollee was not eligible on the service date")
        return Assessment(action="REJECT", degraded=degraded, rationale=rationale)

    # 2. Confirmed overbilling is recoverable money.
    price = output_of("price_integrity")
    if price is not None and (price.get("overbilled_amount") or 0) > 0:
        rationale.append(
            f"claims.price_integrity: {price['overbilled_lines']} line(s) billed "
            f"{price['overbilled_amount']} above tariff"
        )
        return Assessment(action="RECOVER_OVERBILLING", degraded=degraded, rationale=rationale)

    # 3. Anything undetermined — including a degraded domain — goes to a human.
    review_reasons: list[str] = []
    if degraded:
        review_reasons.append("one or more assessment domains were unavailable")
    if eligibility is None:
        review_reasons.append("eligibility could not be assessed")
    elif eligibility.get("verdict") is None:
        review_reasons.append(
            "claims.eligibility: undetermined "
            f"(data gaps: {', '.join(eligibility.get('data_gaps') or []) or 'unspecified'})"
        )
    if price is None:
        review_reasons.append("price integrity could not be assessed")
    elif price.get("verdict") is None:
        review_reasons.append(
            f"claims.price_integrity: {price.get('unvalidatable_lines', 0)} line(s) could not "
            "be validated against a tariff"
        )
    drug = output_of("drug_safety")
    if drug is None:
        review_reasons.append("drug safety could not be assessed")
    elif drug.get("verdict") is None:
        flags = ", ".join(drug.get("restriction_flags") or []) or "soft findings"
        review_reasons.append(f"claims.drug_safety: unresolved flags ({flags})")
    elif drug.get("verdict") is False:
        review_reasons.append("claims.drug_safety: a hard drug-safety failure")
    quality = output_of("quality_score")
    if quality is None:
        review_reasons.append("quality score could not be computed")
    else:
        score = (quality.get("quality") or {}).get("score")
        if score is not None and score < REVIEW_QUALITY_FLOOR:
            review_reasons.append(
                f"claims.quality_score: {score} is below the review floor ({REVIEW_QUALITY_FLOOR})"
            )

    if review_reasons:
        return Assessment(action="REVIEW", degraded=degraded, rationale=rationale + review_reasons)

    rationale.append("all domains affirmatively clean")
    return Assessment(action="APPROVE", degraded=degraded, rationale=rationale)
