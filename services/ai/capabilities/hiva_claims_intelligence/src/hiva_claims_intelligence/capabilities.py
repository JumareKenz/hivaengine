"""
The claims.* capability family — Phase 2A increment 1 (PHASE2.md §4).

Seven capabilities over one upstream engine, in two kinds:

*Projections* — claims.validate, claims.price_integrity, claims.eligibility, claims.drug_safety,
claims.anomaly — run the upstream vetting engine restricted to the relevant checks and return a
typed interpretation of its findings. The interpretation vocabulary (which remark codes mean
overbilling, which mean a data gap) lives in findings.py, verified against the check sources.

*Derivations* — claims.quality_score, claims.financial_impact — compute genuinely new results
(deterministic scoring, money exposure) from a full deterministic run. Their formulas live in
scoring.py and are part of their contract.

Not present, deliberately (see the PHASE2.md §4 disposition table): duplicate detection and
provider-risk capabilities await additive upstream surfaces; coding/unbundling/modifier/contract
capabilities await a real installed rule pack (rulepacks.py) — refusing to register beats
registering a pretense.

Every descriptor: `requires_phi_access=True` (claims data is PHI — declarative today, per the
platform's honest-gap policy), read-only (`mutating=False`), `org_admin`-gated like
claimify.vet_claim, and an explicit `timeout_seconds` enforced by the host.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityDomain,
    CapabilityPermissions,
    CapabilityRequest,
    CapabilityResult,
    Stability,
)
from shared.fabric.ports import SecretResolver

from hiva_claims_intelligence.base import ClaimsCapabilityBase
from hiva_claims_intelligence.findings import (
    DEVIATION_CODES,
    DOSAGE_CHECK,
    Finding,
    FindingStatus,
    OVERBILLING_CODES,
    PRIOR_AUTH_CODES,
    RESTRICTION_FLAG_CODES,
    UNDERBILLING_CODES,
    line_delta,
    parse_findings,
    price_findings,
)
from hiva_claims_intelligence.scoring import (
    FinancialImpact,
    QualityScore,
    financial_impact,
    quality_score,
)
from hiva_claims_intelligence.upstream import VettingUpstream

import time

OWNER = "hiva-claims-intelligence"
FAMILY_VERSION = "0.1.0"
DOMAIN = CapabilityDomain.REVENUE_INTELLIGENCE
DOCUMENTATION = "docs/platform/PHASE2.md §4 (Phase 2A — Claims Intelligence)"
HEALTHCARE_DOMAINS = ["revenue_cycle_management", "payer_claims_review"]

REVENUE_INTELLIGENCE_WORKFLOW_TAGS = [
    "underpayment_detection",
    "contract_compliance",
    "revenue_leakage_detection",
    "payment_variance_analysis",
]
"""Phase 3 (docs/platform/PHASE3-REVENUE-INTELLIGENCE.md): these are the enterprise workflow
names for money already computed by claims.price_integrity (underbilled_lines/_amount, the
tariff comparison that IS this data's only real payer-contract-rate proxy) and
claims.financial_impact (underbilled_exposure, total_adjustment, per-line deltas) — real, already
shipped, just not previously labeled with these marketplace-facing tags."""
REVENUE_INTELLIGENCE_DOCUMENTATION = (
    "docs/platform/PHASE2.md §4 (Phase 2A — Claims Intelligence); revenue-intelligence workflow "
    "mapping: docs/platform/PHASE3-REVENUE-INTELLIGENCE.md"
)


def _permissions(timeout_seconds: float) -> CapabilityPermissions:
    return CapabilityPermissions(
        required_roles=["org_admin"],
        mutating=False,
        requires_approval=False,
        timeout_seconds=timeout_seconds,
        requires_phi_access=True,
    )


# ── Shared input models ────────────────────────────────────────────────────────


class ClaimRef(BaseModel):
    claim_id: str = Field(min_length=1, description="Identifier of the claim to analyze.")
    connection_id: str | None = Field(
        default=None,
        description="Which of the org's registered claim-database connections to read from. "
        "Defaults to the org's configured default.",
    )


class TriState(BaseModel):
    """PASS/FAIL/undetermined verdicts share one honest shape: `verdict` is None when the
    deterministic checks could not decide (data gaps, QUERY-level findings) — never coerced to a
    boolean the data doesn't support."""

    verdict: bool | None = None
    status: str = Field(description="Upstream roll-up for the executed checks: PASS|QUERY|REJECT.")


# ── claims.validate ────────────────────────────────────────────────────────────


class ValidateInput(ClaimRef):
    include_ai_recommendation: bool = Field(
        default=True,
        description="Include the LLM-generated narrative recommendation. Disabling is markedly "
        "faster; the deterministic checks never call a model.",
    )
    checks: list[str] | None = Field(
        default=None,
        description="Restrict to specific upstream checks (price, dosage, eligibility, "
        "drug_flags). Defaults to all.",
    )


class ValidateOutput(BaseModel):
    claim_id: str
    vetting_status: str = Field(description="PASS | QUERY | REJECT.")
    findings: list[Finding] = Field(default_factory=list)
    claim_summary: dict[str, Any] | None = None
    ai_recommendation: dict[str, Any] | None = None
    vetting_id: str | None = None
    checks_run: list[str] = Field(default_factory=list)


class ClaimsValidateCapability(ClaimsCapabilityBase):
    """Full deterministic validation of one claim — the complete upstream check suite, typed.

    Functional successor to claimify.vet_claim (which keeps serving existing callers unchanged);
    the difference is the contract: findings are typed rather than raw dicts, and the
    pass-through `raw` blob is gone.
    """

    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="claims.validate",
        version=FAMILY_VERSION,
        title="Validate an insurance claim",
        description=(
            "Run the platform's deterministic claims-vetting suite (price vs tariff with "
            "historical-stats thresholds, dosage validity, enrollee eligibility, drug "
            "restriction flags) against one claim, with an optional AI-generated narrative "
            "recommendation. Read-only."
        ),
        category="claims",
        stability=Stability.BETA,
        permissions=_permissions(timeout_seconds=120.0),
        tags=["claims", "validation", "vetting"],
        owner=OWNER,
        domain=DOMAIN,
        supported_healthcare_domains=HEALTHCARE_DOMAINS,
        documentation=DOCUMENTATION,
        input_model=ValidateInput,
        output_model=ValidateOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = ValidateInput.model_validate(request.payload)
        started = time.monotonic()
        response = await self._vet(
            ctx,
            claim_id=parsed.claim_id,
            connection_id=parsed.connection_id,
            checks=parsed.checks,
            include_ai_recommendation=parsed.include_ai_recommendation,
        )
        output = ValidateOutput(
            claim_id=response.get("claim_id", parsed.claim_id),
            vetting_status=response.get("vetting_status", "UNKNOWN"),
            findings=parse_findings(response.get("checks") or []),
            claim_summary=response.get("claim_summary"),
            ai_recommendation=response.get("ai_recommendation"),
            vetting_id=(response.get("metadata") or {}).get("vetting_id"),
            checks_run=(response.get("metadata") or {}).get("checks_run") or [],
        )
        return self._result(output.model_dump(), ctx, started)


# ── claims.price_integrity ─────────────────────────────────────────────────────


class PriceIntegrityOutput(TriState):
    claim_id: str
    lines_evaluated: int = 0
    overbilled_lines: int = 0
    underbilled_lines: int = 0
    unvalidatable_lines: int = 0
    overbilled_amount: float = Field(
        default=0.0, description="Σ (submitted − approved) line totals on lines billed above tariff."
    )
    underbilled_amount: float = Field(
        default=0.0, description="Σ (approved − submitted) line totals on lines billed below tariff."
    )
    findings: list[Finding] = Field(default_factory=list)


class PriceIntegrityCapability(ClaimsCapabilityBase):
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="claims.price_integrity",
        version=FAMILY_VERSION,
        title="Detect over- and under-billing on a claim",
        description=(
            "Run the tariff price check against every line of a claim and classify each line as "
            "overbilled (above tariff / historical pattern), underbilled (below tariff), within "
            "tolerance, or unvalidatable (no usable tariff data), with the money amounts of each "
            "bucket. Thresholds are stats-informed upstream (agency P90 history) where history "
            "exists. Verdict: true = every priceable line within tolerance; false = at least one "
            "hard tariff breach; null = only soft flags or data gaps."
        ),
        category="claims",
        stability=Stability.EXPERIMENTAL,
        permissions=_permissions(timeout_seconds=60.0),
        tags=["claims", "overbilling", "underbilling", "payment-integrity"],
        owner=OWNER,
        domain=DOMAIN,
        supported_healthcare_domains=HEALTHCARE_DOMAINS
        + REVENUE_INTELLIGENCE_WORKFLOW_TAGS,
        documentation=REVENUE_INTELLIGENCE_DOCUMENTATION,
        input_model=ClaimRef,
        output_model=PriceIntegrityOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = ClaimRef.model_validate(request.payload)
        started = time.monotonic()
        response = await self._vet(
            ctx, claim_id=parsed.claim_id, connection_id=parsed.connection_id, checks=["price"]
        )
        findings = price_findings(parse_findings(response.get("checks") or []))

        overbilled = [f for f in findings if f.remark_code in OVERBILLING_CODES]
        underbilled = [f for f in findings if f.remark_code in UNDERBILLING_CODES]
        gaps = [f for f in findings if f.is_data_gap]

        over_amount = sum(d for f in overbilled if (d := line_delta(f)) is not None and d > 0)
        under_amount = sum(-d for f in underbilled if (d := line_delta(f)) is not None and d < 0)

        if any(f.status is FindingStatus.FAIL for f in findings):
            verdict: bool | None = False
        elif any(f.status is FindingStatus.QUERY for f in findings):
            verdict = None
        else:
            verdict = True

        output = PriceIntegrityOutput(
            claim_id=response.get("claim_id", parsed.claim_id),
            verdict=verdict,
            status=response.get("vetting_status", "UNKNOWN"),
            lines_evaluated=len(findings),
            overbilled_lines=len(overbilled),
            underbilled_lines=len(underbilled),
            unvalidatable_lines=len(gaps),
            overbilled_amount=round(float(over_amount), 2),
            underbilled_amount=round(float(under_amount), 2),
            findings=findings,
        )
        return self._result(output.model_dump(), ctx, started)


# ── claims.eligibility ─────────────────────────────────────────────────────────


class EligibilityOutput(TriState):
    claim_id: str
    findings: list[Finding] = Field(default_factory=list)
    data_gaps: list[str] = Field(
        default_factory=list,
        description="Remark codes for information that was missing (e.g. NO_ENROLLEE_DATA).",
    )


class EligibilityCapability(ClaimsCapabilityBase):
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="claims.eligibility",
        version=FAMILY_VERSION,
        title="Verify enrollee eligibility for a claim",
        description=(
            "Check that the enrollee behind a claim was active and covered on the service date "
            "(enrollment window, termination, dependant status). Verdict: true = eligible, "
            "false = a hard eligibility failure, null = undetermined (missing enrollee/claim "
            "data — listed in data_gaps)."
        ),
        category="claims",
        stability=Stability.EXPERIMENTAL,
        permissions=_permissions(timeout_seconds=60.0),
        tags=["claims", "eligibility"],
        owner=OWNER,
        domain=DOMAIN,
        supported_healthcare_domains=HEALTHCARE_DOMAINS,
        documentation=DOCUMENTATION,
        input_model=ClaimRef,
        output_model=EligibilityOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = ClaimRef.model_validate(request.payload)
        started = time.monotonic()
        response = await self._vet(
            ctx, claim_id=parsed.claim_id, connection_id=parsed.connection_id, checks=["eligibility"]
        )
        findings = parse_findings(response.get("checks") or [])

        if any(f.status is FindingStatus.FAIL for f in findings):
            verdict: bool | None = False
        elif any(f.status is FindingStatus.QUERY for f in findings):
            verdict = None
        else:
            verdict = True

        output = EligibilityOutput(
            claim_id=response.get("claim_id", parsed.claim_id),
            verdict=verdict,
            status=response.get("vetting_status", "UNKNOWN"),
            findings=findings,
            data_gaps=sorted({f.remark_code for f in findings if f.is_data_gap and f.remark_code}),
        )
        return self._result(output.model_dump(), ctx, started)


# ── claims.drug_safety ─────────────────────────────────────────────────────────


class DrugSafetyOutput(TriState):
    claim_id: str
    findings: list[Finding] = Field(default_factory=list)
    restriction_flags: list[str] = Field(
        default_factory=list,
        description="Distinct restriction codes raised (REQUIRES_PRIOR_AUTH, "
        "CONTROLLED_SUBSTANCE, HIGH_COST_BIOLOGIC, BRAND_WITH_GENERIC_AVAILABLE, "
        "DUPLICATE_DRUG_CLASS).",
    )
    dosage_issues: int = 0
    restriction_issues: int = 0


class DrugSafetyCapability(ClaimsCapabilityBase):
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="claims.drug_safety",
        version=FAMILY_VERSION,
        title="Check drug safety and restriction flags on a claim",
        description=(
            "Run dosage validity (days-supply plausibility, quantity-per-day outliers against "
            "historical patterns) and drug restriction checks (prior-auth requirements, "
            "controlled substances, brand-vs-generic, duplicate drug classes) on a claim's "
            "medication lines. This is restriction/dosage screening against the tenant's own "
            "drug catalog — NOT pharmacological drug–drug interaction checking, which requires "
            "an interaction knowledge base (see PHASE2.md §4 row 5)."
        ),
        category="claims",
        stability=Stability.EXPERIMENTAL,
        permissions=_permissions(timeout_seconds=60.0),
        tags=["claims", "drug-safety", "pharmacy"],
        owner=OWNER,
        domain=DOMAIN,
        supported_healthcare_domains=HEALTHCARE_DOMAINS,
        documentation=DOCUMENTATION,
        input_model=ClaimRef,
        output_model=DrugSafetyOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = ClaimRef.model_validate(request.payload)
        started = time.monotonic()
        response = await self._vet(
            ctx,
            claim_id=parsed.claim_id,
            connection_id=parsed.connection_id,
            checks=["dosage", "drug_flags"],
        )
        findings = parse_findings(response.get("checks") or [])

        if any(f.status is FindingStatus.FAIL for f in findings):
            verdict: bool | None = False
        elif any(f.status is FindingStatus.QUERY for f in findings):
            verdict = None
        else:
            verdict = True

        output = DrugSafetyOutput(
            claim_id=response.get("claim_id", parsed.claim_id),
            verdict=verdict,
            status=response.get("vetting_status", "UNKNOWN"),
            findings=findings,
            restriction_flags=sorted(
                {f.remark_code for f in findings if f.remark_code in RESTRICTION_FLAG_CODES}
            ),
            dosage_issues=sum(
                1 for f in findings if f.check == DOSAGE_CHECK and f.status is not FindingStatus.PASS
            ),
            restriction_issues=sum(
                1 for f in findings if f.check != DOSAGE_CHECK and f.status is not FindingStatus.PASS
            ),
        )
        return self._result(output.model_dump(), ctx, started)


# ── claims.prior_authorization_flag ────────────────────────────────────────────


class PriorAuthorizationFlagOutput(TriState):
    claim_id: str
    findings: list[Finding] = Field(default_factory=list)
    lines_requiring_prior_auth: int = 0


class PriorAuthorizationFlagCapability(ClaimsCapabilityBase):
    """Phase 3 (docs/platform/PHASE3-REVENUE-INTELLIGENCE.md): a narrow lens onto the same
    drug_flags data claims.drug_safety already reports, isolating just the REQUIRES_PRIOR_AUTH
    remark code — the only real prior-authorization data anywhere in this codebase. This is a
    flag detector, NOT a prior-authorization request/response tracking workflow: there is no PA
    submission, approval, or status data upstream to track."""

    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="claims.prior_authorization_flag",
        version=FAMILY_VERSION,
        title="Flag claim lines that require prior authorization",
        description=(
            "Run the drug restriction check and report which lines, if any, are flagged "
            "REQUIRES_PRIOR_AUTH by the tenant's drug catalog. Verdict: true = no lines require "
            "prior authorization (safe to straight-through process), false = at least one line "
            "does, null = undetermined (data gap on the drug-flag check). Narrower than "
            "claims.drug_safety, which reports the full restriction-flag set (controlled "
            "substances, biologics, generics, duplicate classes) — use that capability if you "
            "need those too."
        ),
        category="claims",
        stability=Stability.EXPERIMENTAL,
        permissions=_permissions(timeout_seconds=60.0),
        tags=["claims", "prior-authorization", "payer-claims-review"],
        owner=OWNER,
        domain=DOMAIN,
        supported_healthcare_domains=HEALTHCARE_DOMAINS + ["prior_authorization"],
        documentation="docs/platform/PHASE3-REVENUE-INTELLIGENCE.md (Prior Authorization)",
        input_model=ClaimRef,
        output_model=PriorAuthorizationFlagOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = ClaimRef.model_validate(request.payload)
        started = time.monotonic()
        response = await self._vet(
            ctx, claim_id=parsed.claim_id, connection_id=parsed.connection_id, checks=["drug_flags"]
        )
        findings = parse_findings(response.get("checks") or [])
        flagged = [f for f in findings if f.remark_code in PRIOR_AUTH_CODES]

        if flagged:
            verdict: bool | None = False
        elif any(f.is_data_gap for f in findings):
            verdict = None
        else:
            verdict = True

        output = PriorAuthorizationFlagOutput(
            claim_id=response.get("claim_id", parsed.claim_id),
            verdict=verdict,
            status=response.get("vetting_status", "UNKNOWN"),
            findings=findings,
            lines_requiring_prior_auth=len(flagged),
        )
        return self._result(output.model_dump(), ctx, started)


# ── claims.anomaly ─────────────────────────────────────────────────────────────


class AnomalyOutput(BaseModel):
    claim_id: str
    anomaly_count: int = 0
    max_price_variance_pct: float | None = None
    anomalies: list[Finding] = Field(default_factory=list)


class AnomalyCapability(ClaimsCapabilityBase):
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="claims.anomaly",
        version=FAMILY_VERSION,
        title="Surface anomalous patterns on a claim",
        description=(
            "Run the price and dosage checks and surface only the deviation findings: prices "
            "outside tariff or the agency's own historical pattern (P90-based thresholds where "
            "history exists), utilization outliers (quantity-per-day), and duplicate drug "
            "classes. A claim with zero anomalies returns an empty list — absence of history "
            "upstream means tariff-only thresholds, not silence."
        ),
        category="claims",
        stability=Stability.EXPERIMENTAL,
        permissions=_permissions(timeout_seconds=60.0),
        tags=["claims", "anomaly-detection", "fraud-signals"],
        owner=OWNER,
        domain=DOMAIN,
        supported_healthcare_domains=HEALTHCARE_DOMAINS,
        documentation=DOCUMENTATION,
        input_model=ClaimRef,
        output_model=AnomalyOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = ClaimRef.model_validate(request.payload)
        started = time.monotonic()
        response = await self._vet(
            ctx,
            claim_id=parsed.claim_id,
            connection_id=parsed.connection_id,
            checks=["price", "dosage", "drug_flags"],
        )
        findings = parse_findings(response.get("checks") or [])
        anomalies = [f for f in findings if f.remark_code in DEVIATION_CODES]
        price_variances = [
            abs(f.variance_pct) for f in anomalies if f.variance_pct is not None
        ]
        output = AnomalyOutput(
            claim_id=response.get("claim_id", parsed.claim_id),
            anomaly_count=len(anomalies),
            max_price_variance_pct=max(price_variances) if price_variances else None,
            anomalies=anomalies,
        )
        return self._result(output.model_dump(), ctx, started)


# ── claims.quality_score ───────────────────────────────────────────────────────


class QualityScoreOutput(BaseModel):
    claim_id: str
    quality: QualityScore
    vetting_status: str


class QualityScoreCapability(ClaimsCapabilityBase):
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="claims.quality_score",
        version=FAMILY_VERSION,
        title="Score the quality of a claim",
        description=(
            "Deterministic 0–100 quality score over the full deterministic check suite, split "
            "into integrity deductions (confirmed defects) and completeness deductions "
            "(information the checks could not obtain). The formula is fixed and documented in "
            "the capability package (scoring.py): FAIL −25 (eligibility FAIL −40), positive "
            "QUERY −10, data-gap −5, floor 0; grades A≥90 B≥75 C≥60 D≥40 else F. No model "
            "involvement — identical findings always produce an identical score."
        ),
        category="claims",
        stability=Stability.EXPERIMENTAL,
        permissions=_permissions(timeout_seconds=60.0),
        tags=["claims", "quality", "scoring"],
        owner=OWNER,
        domain=DOMAIN,
        supported_healthcare_domains=HEALTHCARE_DOMAINS,
        documentation=DOCUMENTATION,
        input_model=ClaimRef,
        output_model=QualityScoreOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = ClaimRef.model_validate(request.payload)
        started = time.monotonic()
        response = await self._vet(
            ctx, claim_id=parsed.claim_id, connection_id=parsed.connection_id, checks=None
        )
        findings = parse_findings(response.get("checks") or [])
        output = QualityScoreOutput(
            claim_id=response.get("claim_id", parsed.claim_id),
            quality=quality_score(findings),
            vetting_status=response.get("vetting_status", "UNKNOWN"),
        )
        return self._result(output.model_dump(), ctx, started)


# ── claims.financial_impact ────────────────────────────────────────────────────


class FinancialImpactOutput(BaseModel):
    claim_id: str
    impact: FinancialImpact
    vetting_status: str


class FinancialImpactCapability(ClaimsCapabilityBase):
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="claims.financial_impact",
        version=FAMILY_VERSION,
        title="Estimate the financial impact of vetting a claim",
        description=(
            "Money view of one deterministic vetting run: submitted vs recommended totals, the "
            "adjustment at stake, overbilled/underbilled exposure per the tariff price check, "
            "the amount on lines that could not be validated, and per-line deltas. Amounts are "
            "in the claim source's own currency."
        ),
        category="claims",
        stability=Stability.EXPERIMENTAL,
        permissions=_permissions(timeout_seconds=60.0),
        tags=["claims", "financial-impact", "payment-integrity"],
        owner=OWNER,
        domain=DOMAIN,
        supported_healthcare_domains=HEALTHCARE_DOMAINS
        + REVENUE_INTELLIGENCE_WORKFLOW_TAGS,
        documentation=REVENUE_INTELLIGENCE_DOCUMENTATION,
        input_model=ClaimRef,
        output_model=FinancialImpactOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = ClaimRef.model_validate(request.payload)
        started = time.monotonic()
        response = await self._vet(
            ctx, claim_id=parsed.claim_id, connection_id=parsed.connection_id, checks=None
        )
        findings = parse_findings(response.get("checks") or [])
        output = FinancialImpactOutput(
            claim_id=response.get("claim_id", parsed.claim_id),
            impact=financial_impact(response.get("claim_summary"), findings),
            vetting_status=response.get("vetting_status", "UNKNOWN"),
        )
        return self._result(output.model_dump(), ctx, started)


# ── claims.list_recent ──────────────────────────────────────────────────────────

MAX_LIST_RECENT_CLAIMS = 50
"""Same bound chatbot_platform's GET /vetting/claims itself enforces server-side — checked again
here so a bad input fails as InvalidCapabilityInput before an upstream round-trip, not just at the
HTTP layer."""


class ListRecentInput(BaseModel):
    since: datetime | None = Field(
        default=None,
        description="Only claims created at or after this timestamp. Defaults to 24 hours ago.",
    )
    limit: int = Field(default=20, ge=1, le=MAX_LIST_RECENT_CLAIMS)
    connection_id: str | None = Field(default=None)


class ClaimListItem(BaseModel):
    claim_id: str
    created_at: datetime
    status: str | None = None
    total_amount: float | None = None


class ListRecentOutput(BaseModel):
    claims: list[ClaimListItem] = Field(default_factory=list)
    count: int = 0


class ListRecentClaimsCapability(ClaimsCapabilityBase):
    """Discovers recent claims for the tenant's own HIP agency — the capability that closes the
    "no upstream route exists to list a tenant's whole claim book" gap
    (revenue_integrity.portfolio_report's own docstring). A dict output (not a bare list), so a
    Composition Engine workflow can fan out over `claims` via `for_each="$steps.<id>.claims"` and
    `$item.claim_id` (see app/fabric/workflows.py's executive.claims_risk_briefing)."""

    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="claims.list_recent",
        version=FAMILY_VERSION,
        title="List recently submitted claims",
        description=(
            "List claims created at or after a given timestamp for the tenant's linked HIP "
            "agency — a discovery index (claim_id/created_at/status/total_amount), not a "
            "vetting result. Requires the tenant's org to be linked to a HIP agency; raises a "
            "clear error otherwise rather than guessing."
        ),
        category="claims",
        stability=Stability.EXPERIMENTAL,
        permissions=_permissions(timeout_seconds=30.0),
        tags=["claims", "discovery", "revenue-leakage-detection"],
        owner=OWNER,
        domain=DOMAIN,
        supported_healthcare_domains=HEALTHCARE_DOMAINS,
        documentation=DOCUMENTATION,
        input_model=ListRecentInput,
        output_model=ListRecentOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = ListRecentInput.model_validate(request.payload)
        started = time.monotonic()
        since = parsed.since or (datetime.now(timezone.utc) - timedelta(hours=24))
        response = await self._list_claims(ctx, since=since, limit=parsed.limit)
        output = ListRecentOutput(
            claims=response.get("claims", []), count=response.get("count", 0)
        )
        return self._result(output.model_dump(mode="json"), ctx, started)


# ── Factory ────────────────────────────────────────────────────────────────────

ALL_CAPABILITY_CLASSES: list[type[ClaimsCapabilityBase]] = [
    ClaimsValidateCapability,
    PriceIntegrityCapability,
    EligibilityCapability,
    DrugSafetyCapability,
    PriorAuthorizationFlagCapability,
    AnomalyCapability,
    QualityScoreCapability,
    FinancialImpactCapability,
    ListRecentClaimsCapability,
]


def build_capabilities(
    secrets: SecretResolver, *, chatbot_platform_base_url: str
) -> list[ClaimsCapabilityBase]:
    """What a host registers. One shared VettingUpstream: one base URL to configure, one client
    behavior to reason about. The host injects its own SecretResolver (ADR-008) — this package
    never knows where credentials live."""
    upstream = VettingUpstream(chatbot_platform_base_url)
    return [cls(secrets=secrets, upstream=upstream) for cls in ALL_CAPABILITY_CLASSES]
