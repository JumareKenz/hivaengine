"""
Aggregation logic for revenue_integrity.portfolio_report — pure, deterministic transformation of
N per-claim revenue_integrity.assess_claim outputs into one portfolio-level summary. Mirrors
assessment.py's separation of policy from I/O: the capability layer only handles fan-out and the
reporting.render call; every number here is a straightforward sum or average over data the
composed capabilities already produced.
"""

from typing import Any

from pydantic import BaseModel, Field

REPORT_COLUMNS = [
    "claim_id",
    "action",
    "overbilled_amount",
    "underbilled_amount",
    "unvalidatable_amount",
    "quality_score",
    "requires_prior_auth",
    "error",
]


class ClaimRow(BaseModel):
    """One row of the portfolio: either a completed assessment's money/action summary, or the
    reason it couldn't be assessed. `error is not None` is the row's own honest failure marker —
    it is excluded from every aggregate below rather than silently coerced to zero."""

    claim_id: str
    action: str | None = None
    degraded: bool = False
    overbilled_amount: float = 0.0
    underbilled_amount: float = 0.0
    unvalidatable_amount: float = 0.0
    quality_score: float | None = None
    requires_prior_auth: bool = False
    error: str | None = None


class PortfolioTotals(BaseModel):
    overbilled_amount: float = 0.0
    underbilled_amount: float = 0.0
    unvalidatable_amount: float = 0.0
    action_counts: dict[str, int] = Field(
        default_factory=dict,
        description="Count of claims per revenue_integrity.assess_claim action "
        "(REJECT/RECOVER_OVERBILLING/REVIEW/APPROVE).",
    )
    avg_quality_score: float | None = None
    prior_auth_flagged_claims: int = 0


def claim_row(
    claim_id: str, assess_output: dict[str, Any] | None, error: str | None
) -> ClaimRow:
    """Builds one row from a revenue_integrity.assess_claim output (its own `domains` dict of
    verbatim claims.* outputs). `error` set means the assessment itself never completed —
    everything else defaults to zero/None rather than guessing."""
    if assess_output is None:
        return ClaimRow(claim_id=claim_id, error=error or "assessment failed")

    domains = assess_output.get("domains") or {}
    assessment = assess_output.get("assessment") or {}

    def domain_output(key: str) -> dict[str, Any] | None:
        outcome = domains.get(key)
        if not outcome or not outcome.get("ok"):
            return None
        return outcome.get("output")

    impact = (domain_output("financial_impact") or {}).get("impact") or {}
    quality = domain_output("quality_score") or {}
    score = (quality.get("quality") or {}).get("score")
    restriction_flags = (domain_output("drug_safety") or {}).get("restriction_flags") or []

    return ClaimRow(
        claim_id=claim_id,
        action=assessment.get("action"),
        degraded=bool(assessment.get("degraded")),
        overbilled_amount=float(impact.get("overbilled_exposure") or 0.0),
        underbilled_amount=float(impact.get("underbilled_exposure") or 0.0),
        unvalidatable_amount=float(impact.get("unvalidatable_amount") or 0.0),
        quality_score=score,
        requires_prior_auth="REQUIRES_PRIOR_AUTH" in restriction_flags,
    )


def summarize(rows: list[ClaimRow]) -> PortfolioTotals:
    ok_rows = [r for r in rows if r.error is None]
    action_counts: dict[str, int] = {}
    for row in ok_rows:
        if row.action:
            action_counts[row.action] = action_counts.get(row.action, 0) + 1
    scores = [r.quality_score for r in ok_rows if r.quality_score is not None]

    return PortfolioTotals(
        overbilled_amount=round(sum(r.overbilled_amount for r in ok_rows), 2),
        underbilled_amount=round(sum(r.underbilled_amount for r in ok_rows), 2),
        unvalidatable_amount=round(sum(r.unvalidatable_amount for r in ok_rows), 2),
        action_counts=action_counts,
        avg_quality_score=round(sum(scores) / len(scores), 1) if scores else None,
        prior_auth_flagged_claims=sum(1 for r in ok_rows if r.requires_prior_auth),
    )


def report_rows(rows: list[ClaimRow]) -> list[dict[str, Any]]:
    """One dict per row, keyed exactly to REPORT_COLUMNS — the shape reporting.render expects."""
    return [{col: getattr(row, col) for col in REPORT_COLUMNS} for row in rows]
