"""
`executive.prioritize_claims_risk` — merges the two independent per-claim signals
`executive.claims_risk_briefing` fans out (`revenue_integrity.assess_claim`, `claims.anomaly`) into
one ranked "what to worry about today" list.

Deliberately NOT registered alongside `register_cross_service_capabilities` in registry.py: every
capability there has a real upstream it can health-check (chatbot_platform, admin_chat). This one
has none — it is pure computation over two capability outputs the caller already has, the same
"the policy IS the product, documented" posture `hiva_revenue_integrity/assessment.py`'s `assess()`
already takes for consolidating five domain verdicts into one action. The scoring function is kept
standalone and pure (no `ctx`, no I/O) so it is unit-testable without the capability plumbing,
exactly like `assess()` is.
"""

import time
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityDomain,
    CapabilityHealth,
    CapabilityPermissions,
    CapabilityRequest,
    CapabilityResult,
    HealthStatus,
    Stability,
)

ACTION_WEIGHT: dict[str, float] = {
    "REJECT": 100.0,
    "RECOVER_OVERBILLING": 75.0,
    "REVIEW": 40.0,
    "APPROVE": 0.0,
}
"""Mirrors `hiva_revenue_integrity/assessment.py`'s own precedence order (REJECT worst, APPROVE
clean) — this module does not invent a second severity ordering for the same action vocabulary."""

REVENUE_ERROR_WEIGHT = 40.0
"""A claim whose revenue assessment failed is scored as REVIEW-equivalent — same fail-safe-default
doctrine `assess()` documents: absence of evidence is never evidence of cleanliness."""

ANOMALY_ERROR_WEIGHT = 20.0
"""A failed anomaly check is a smaller, but real, data-gap signal — not silence."""

ANOMALY_COUNT_WEIGHT = 10.0
ANOMALY_COUNT_CAP = 50.0
"""Per anomaly, capped so a claim with an unusually large anomaly list cannot alone dwarf every
action-severity signal."""

VARIANCE_WEIGHT = 0.2
"""Per percentage point of `max_price_variance_pct`."""


class PrioritizeClaimsRiskInput(BaseModel):
    revenue_assessments: list[dict[str, Any]] = Field(
        default_factory=list,
        description="A revenue_integrity.assess_claim for-each step's .items rows verbatim "
        "({item, output, error, approval_required} per claim).",
    )
    anomaly_assessments: list[dict[str, Any]] = Field(
        default_factory=list,
        description="A claims.anomaly for-each step's .items rows verbatim, same shape.",
    )


class PriorityRow(BaseModel):
    claim_id: str
    priority_score: float
    revenue_action: str | None = None
    revenue_error: str | None = None
    anomaly_count: int = 0
    max_price_variance_pct: float | None = None
    anomaly_error: str | None = None
    reasons: list[str] = Field(default_factory=list)


class PrioritizeClaimsRiskOutput(BaseModel):
    ranked_claims: list[PriorityRow] = Field(default_factory=list)
    count: int = 0


def _claim_id_of(row: dict[str, Any]) -> str | None:
    """The for-each row's own `item` (the discover row) is the reliable join key — `output` is
    `None` on a failed item, but `item` is always present."""
    item = row.get("item") or {}
    return item.get("claim_id")


def _score_revenue(row: dict[str, Any] | None) -> tuple[float, str | None, str | None, list[str]]:
    if row is None:
        return 0.0, None, None, []
    error = row.get("error")
    if error:
        return REVENUE_ERROR_WEIGHT, None, error, [f"revenue assessment failed: {error}"]
    output = row.get("output") or {}
    action = (output.get("assessment") or {}).get("action")
    weight = ACTION_WEIGHT.get(action, REVENUE_ERROR_WEIGHT)
    return weight, action, None, [f"revenue: {action}"] if action else []


def _score_anomaly(row: dict[str, Any] | None) -> tuple[float, int, float | None, str | None, list[str]]:
    if row is None:
        return 0.0, 0, None, None, []
    error = row.get("error")
    if error:
        return ANOMALY_ERROR_WEIGHT, 0, None, error, [f"anomaly check failed: {error}"]
    output = row.get("output") or {}
    count = output.get("anomaly_count") or 0
    variance = output.get("max_price_variance_pct")
    score = min(count * ANOMALY_COUNT_WEIGHT, ANOMALY_COUNT_CAP) + (variance or 0.0) * VARIANCE_WEIGHT
    reasons = []
    if count:
        variance_note = f", max variance {variance}%" if variance is not None else ""
        reasons.append(f"anomaly: {count} anomalies{variance_note}")
    return score, count, variance, None, reasons


def prioritize_claims_risk(
    revenue_assessments: list[dict[str, Any]],
    anomaly_assessments: list[dict[str, Any]],
) -> PrioritizeClaimsRiskOutput:
    """Joins the two for-each aggregates by claim_id (the discover row's `item.claim_id`, not
    `output.claim_id` — the latter is `None` on a failed item) and ranks descending by a
    deterministic `priority_score`, tiebroken by `claim_id` so ordering never depends on input
    iteration order. A claim_id present on only one side is still surfaced (union, not
    intersection) rather than silently dropped — both for-each steps fan out over the same
    `$steps.discover.claims` list, so a mismatch would itself be a signal worth seeing."""
    revenue_by_id = {cid: row for row in revenue_assessments if (cid := _claim_id_of(row))}
    anomaly_by_id = {cid: row for row in anomaly_assessments if (cid := _claim_id_of(row))}

    rows: list[PriorityRow] = []
    for claim_id in sorted(set(revenue_by_id) | set(anomaly_by_id)):
        rev_score, action, rev_error, rev_reasons = _score_revenue(revenue_by_id.get(claim_id))
        anom_score, count, variance, anom_error, anom_reasons = _score_anomaly(anomaly_by_id.get(claim_id))
        rows.append(
            PriorityRow(
                claim_id=claim_id,
                priority_score=rev_score + anom_score,
                revenue_action=action,
                revenue_error=rev_error,
                anomaly_count=count,
                max_price_variance_pct=variance,
                anomaly_error=anom_error,
                reasons=rev_reasons + anom_reasons,
            )
        )

    rows.sort(key=lambda r: (-r.priority_score, r.claim_id))
    return PrioritizeClaimsRiskOutput(ranked_claims=rows, count=len(rows))


class PrioritizeClaimsRiskCapability:
    """Thin wrapper around `prioritize_claims_risk` — no upstream, no credential, no I/O."""

    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="executive.prioritize_claims_risk",
        version="0.1.0",
        title="Rank claims by combined revenue and anomaly risk",
        description=(
            "Joins a revenue-integrity assessment fan-out and a claims-anomaly fan-out (both "
            "produced by executive.claims_risk_briefing's for-each steps) by claim_id and "
            "produces one descending-ranked list, so a caller sees the claims most worth "
            "reviewing today without cross-referencing two separate reports."
        ),
        category="executive",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin", "org_viewer"],
            mutating=False,
            requires_approval=False,
        ),
        tags=["executive-copilot", "claims", "prioritization"],
        owner="hiva-composition-engine",
        domain=CapabilityDomain.REVENUE_INTELLIGENCE,
        supported_healthcare_domains=["revenue_cycle_management", "payer_claims_review"],
        documentation="docs/platform/PHASE4-COMPOSITION-ENGINE.md (Executive Copilot)",
        input_model=PrioritizeClaimsRiskInput,
        output_model=PrioritizeClaimsRiskOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = PrioritizeClaimsRiskInput.model_validate(request.payload)
        started = time.monotonic()
        output = prioritize_claims_risk(parsed.revenue_assessments, parsed.anomaly_assessments)
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=output.model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        """No upstream to probe — pure computation is either present or it isn't."""
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail="Pure computation; no upstream.")
