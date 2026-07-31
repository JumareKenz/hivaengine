"""
Package-owned derivations over vetting findings: claim quality scoring and financial impact.

These are the two Phase 2A features that are *new logic* rather than projections of the upstream
engine (PHASE2.md §4 rows 9–10), so they live here — deterministic, documented, and testable in
isolation — never inside an LLM prompt. Both consume only the typed findings and the upstream
claim summary; neither touches a database or the network, which is what keeps every capability
built on them a single upstream round-trip.
"""

from typing import Any

from pydantic import BaseModel, Field

from hiva_claims_intelligence.findings import (
    ELIGIBILITY_CHECK,
    Finding,
    FindingStatus,
    OVERBILLING_CODES,
    UNDERBILLING_CODES,
    line_delta,
    price_findings,
)

# ── Quality scoring ────────────────────────────────────────────────────────────

FAIL_PENALTY = 25.0
ELIGIBILITY_FAIL_PENALTY = 40.0
"""An ineligible enrollee invalidates the whole claim, not one line — weighted accordingly."""
QUERY_PENALTY = 10.0
DATA_GAP_PENALTY = 5.0
"""A finding that says "could not be validated" (missing tariff, incomplete dosage data, absent
enrollee record) is a documentation-completeness defect, not a confirmed integrity defect — it
deducts less than a QUERY that positively flags something."""

GRADE_BANDS = [(90.0, "A"), (75.0, "B"), (60.0, "C"), (40.0, "D"), (0.0, "F")]


class QualityScore(BaseModel):
    """Deterministic claim quality score. The formula is the contract: 100 minus the documented
    penalty per finding (see module constants), floored at 0. No model, no randomness — two runs
    over the same findings produce the same score, which is what makes it usable in workflow
    routing and trend reporting."""

    score: float = Field(ge=0.0, le=100.0)
    grade: str
    integrity_deduction: float
    completeness_deduction: float
    findings_scored: int
    breakdown: dict[str, float] = Field(
        default_factory=dict,
        description="Deduction attributed to each check (e.g. price_comparison → 20.0).",
    )


def quality_score(findings: list[Finding]) -> QualityScore:
    integrity = 0.0
    completeness = 0.0
    breakdown: dict[str, float] = {}

    for f in findings:
        if f.status is FindingStatus.PASS:
            continue
        if f.is_data_gap:
            penalty, bucket = DATA_GAP_PENALTY, "completeness"
        elif f.status is FindingStatus.FAIL:
            penalty = ELIGIBILITY_FAIL_PENALTY if f.check == ELIGIBILITY_CHECK else FAIL_PENALTY
            bucket = "integrity"
        else:  # QUERY that positively flags something
            penalty, bucket = QUERY_PENALTY, "integrity"

        if bucket == "integrity":
            integrity += penalty
        else:
            completeness += penalty
        breakdown[f.check] = breakdown.get(f.check, 0.0) + penalty

    score = max(0.0, 100.0 - integrity - completeness)
    grade = next(g for threshold, g in GRADE_BANDS if score >= threshold)
    return QualityScore(
        score=round(score, 1),
        grade=grade,
        integrity_deduction=round(integrity, 1),
        completeness_deduction=round(completeness, 1),
        findings_scored=len(findings),
        breakdown={k: round(v, 1) for k, v in breakdown.items()},
    )


# ── Financial impact ───────────────────────────────────────────────────────────


class LineImpact(BaseModel):
    line_id: Any | None = None
    service_code: Any | None = None
    service_name: str | None = None
    remark_code: str | None = None
    submitted_total: float | None = None
    approved_total: float | None = None
    delta: float | None = Field(
        default=None, description="submitted − approved; positive = billed above tariff."
    )


class FinancialImpact(BaseModel):
    """Money view of one vetting run. Amounts are in the claim source's own currency — the HIP
    schema does not carry a currency code, and inventing one here would be a guess."""

    total_submitted: float | None = None
    total_recommended: float | None = None
    total_adjustment: float | None = Field(
        default=None,
        description="submitted − recommended across the claim; the amount at stake if the "
        "vetting recommendation is applied as-is.",
    )
    adjustment_pct: float | None = None
    overbilled_exposure: float = Field(
        default=0.0,
        description="Σ positive line deltas on lines the price check flagged above tariff.",
    )
    underbilled_exposure: float = Field(
        default=0.0,
        description="Σ |negative line deltas| on lines flagged below tariff — potential "
        "provider revenue leakage on this claim.",
    )
    unvalidatable_amount: float = Field(
        default=0.0,
        description="Σ submitted totals of lines with no usable tariff/price data — money the "
        "deterministic checks could not confirm either way.",
    )
    line_impacts: list[LineImpact] = Field(default_factory=list)


def financial_impact(
    claim_summary: dict[str, Any] | None, findings: list[Finding]
) -> FinancialImpact:
    summary = claim_summary or {}
    total_submitted = _f(summary.get("total_submitted_amount"))
    total_recommended = _f(summary.get("total_recommended_amount"))

    total_adjustment = None
    adjustment_pct = None
    if total_submitted is not None and total_recommended is not None:
        total_adjustment = round(total_submitted - total_recommended, 2)
        if total_submitted:
            adjustment_pct = round(total_adjustment / total_submitted * 100.0, 2)

    overbilled = 0.0
    underbilled = 0.0
    unvalidatable = 0.0
    impacts: list[LineImpact] = []

    for f in price_findings(findings):
        delta = line_delta(f)
        submitted_total = _f(f.details.get("line_total_submitted"))
        if f.remark_code in OVERBILLING_CODES and delta is not None and delta > 0:
            overbilled += delta
        elif f.remark_code in UNDERBILLING_CODES and delta is not None and delta < 0:
            underbilled += -delta
        elif f.is_data_gap:
            # NO_TARIFF findings carry submitted_value (unit price) but no line totals; fall
            # back so the unvalidated money is still counted rather than silently dropped.
            amount = submitted_total if submitted_total is not None else f.submitted_value
            if amount is not None:
                unvalidatable += amount
        if f.status is not FindingStatus.PASS:
            impacts.append(
                LineImpact(
                    line_id=f.line_id,
                    service_code=f.service_code,
                    service_name=f.service_name,
                    remark_code=f.remark_code,
                    submitted_total=submitted_total,
                    approved_total=_f(f.details.get("line_total_approved")),
                    delta=None if delta is None else round(delta, 2),
                )
            )

    return FinancialImpact(
        total_submitted=total_submitted,
        total_recommended=total_recommended,
        total_adjustment=total_adjustment,
        adjustment_pct=adjustment_pct,
        overbilled_exposure=round(overbilled, 2),
        underbilled_exposure=round(underbilled, 2),
        unvalidatable_amount=round(unvalidatable, 2),
        line_impacts=impacts,
    )


def _f(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
