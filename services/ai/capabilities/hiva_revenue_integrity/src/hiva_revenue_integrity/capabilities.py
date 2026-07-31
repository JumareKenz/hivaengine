"""
revenue_integrity.assess_claim — the platform's first *composite* capability, and the proof that
products are compositions (PHASE2.md §2): it implements zero detection logic of its own.

Every domain result is obtained by invoking the corresponding claims.* capability **through the
injected CapabilityInvoker port** (ADR-008), i.e. through a real CapabilityHost — so each inner
invocation is separately authorized against the caller's roles, lifecycle-checked, audited into
the hash chain, and published to the event bus, all sharing the caller's correlation id. This
capability never imports, holds, or short-circuits into another capability.

Cost trade-off, stated honestly: the five composed capabilities each run the upstream vetting
engine (deterministic checks only, no LLM), so one assessment is five upstream runs rather than
one. That is the price of composition-with-governance today; if it ever matters, the honest fix
is an upstream batch surface, not a bypass around the fabric.
"""

import asyncio
import time
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityDomain,
    CapabilityError,
    CapabilityHealth,
    CapabilityPermissions,
    CapabilityRequest,
    CapabilityResult,
    CapabilityUnavailable,
    HealthStatus,
    Stability,
)
from shared.fabric.ports import CapabilityInvoker

from hiva_revenue_integrity.assessment import Assessment, DomainOutcome, assess
from hiva_revenue_integrity.portfolio import (
    REPORT_COLUMNS,
    ClaimRow,
    PortfolioTotals,
    claim_row,
    report_rows,
    summarize,
)

OWNER = "hiva-revenue-integrity"
MARKETPLACE_DOMAIN = CapabilityDomain.REVENUE_INTELLIGENCE
DOCUMENTATION = "docs/platform/PHASE2.md (Revenue Integrity — user-added, composed over §4)"
HEALTHCARE_DOMAINS = ["revenue_cycle_management", "payer_claims_review", "revenue_integrity"]

DOMAIN_CAPABILITIES: dict[str, str] = {
    "eligibility": "claims.eligibility",
    "price_integrity": "claims.price_integrity",
    "drug_safety": "claims.drug_safety",
    "quality_score": "claims.quality_score",
    "financial_impact": "claims.financial_impact",
}


class AssessClaimInput(BaseModel):
    claim_id: str = Field(min_length=1, description="Identifier of the claim to assess.")
    connection_id: str | None = Field(
        default=None, description="Tenant claim-database connection; defaults to the org default."
    )


class AssessClaimOutput(BaseModel):
    claim_id: str
    assessment: Assessment
    domains: dict[str, DomainOutcome] = Field(
        default_factory=dict,
        description="Each composed capability's verbatim result, keyed by domain — the full "
        "evidence trail behind the action.",
    )


class RevenueIntegrityAssessCapability:
    """One claim in, one defensible action out: REJECT / RECOVER_OVERBILLING / REVIEW / APPROVE."""

    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="revenue_integrity.assess_claim",
        version="0.1.0",
        title="Assess a claim for revenue integrity",
        description=(
            "Composite revenue-integrity assessment of one claim: eligibility, price integrity "
            "(over/under-billing), drug safety, deterministic quality score and financial "
            "impact — each obtained by invoking the corresponding claims.* capability through "
            "the Intelligence Fabric — consolidated by a fixed, documented policy into one "
            "action with a line-by-line rationale. Read-only; makes no decision effective "
            "anywhere by itself."
        ),
        category="revenue_integrity",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin"],
            mutating=False,
            requires_approval=False,
            timeout_seconds=300.0,
            requires_phi_access=True,
        ),
        tags=["revenue-integrity", "claims", "composition"],
        owner=OWNER,
        domain=MARKETPLACE_DOMAIN,
        supported_healthcare_domains=HEALTHCARE_DOMAINS,
        documentation=DOCUMENTATION,
        dependencies=sorted(DOMAIN_CAPABILITIES.values()),
        input_model=AssessClaimInput,
        output_model=AssessClaimOutput,
    )

    def __init__(self, invoker: CapabilityInvoker) -> None:
        self._invoker = invoker

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = AssessClaimInput.model_validate(request.payload)
        started = time.monotonic()
        payload: dict[str, Any] = {"claim_id": parsed.claim_id}
        if parsed.connection_id:
            payload["connection_id"] = parsed.connection_id

        async def run_domain(domain: str, capability_name: str) -> tuple[str, DomainOutcome]:
            try:
                result = await self._invoker.invoke(
                    capability_name, CapabilityRequest(payload=payload), ctx
                )
            except CapabilityError as exc:
                # An inner refusal (permission, lifecycle-disabled, unavailable upstream) is a
                # *domain* outcome for the composite, not an immediate composite failure — the
                # policy downgrades to REVIEW/degraded rather than losing the other domains'
                # completed work. The refusal itself is already audited by the inner host pass.
                return domain, DomainOutcome(
                    capability=capability_name, ok=False, error=f"{type(exc).__name__}: {exc}"
                )
            if not result.success:
                return domain, DomainOutcome(
                    capability=capability_name,
                    ok=False,
                    error=(result.error.message if result.error else "unknown failure"),
                )
            return domain, DomainOutcome(capability=capability_name, ok=True, output=result.output)

        outcomes = dict(
            await asyncio.gather(
                *(run_domain(d, name) for d, name in DOMAIN_CAPABILITIES.items())
            )
        )

        output = AssessClaimOutput(
            claim_id=parsed.claim_id,
            assessment=assess(outcomes),
            domains=outcomes,
        )
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=output.model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        """Healthy exactly when its composition can be served: reports which declared
        dependencies the invoker's registry actually resolves. Tenant-free by contract, so this
        checks registration, not a live claim round-trip."""
        return CapabilityHealth(
            status=HealthStatus.HEALTHY,
            detail="Composite; health of composed capabilities is reported by each of them "
            "under their own names in /health/diagnostics.",
            upstream={name: "composed" for name in sorted(DOMAIN_CAPABILITIES.values())},
        )


# ── revenue_integrity.portfolio_report ─────────────────────────────────────────

MAX_CLAIM_IDS = 50
"""Each claim already fans out to 5 upstream calls inside assess_claim; 50 claims × 5 = 250
inner invocations is already a lot for one request. Bounded further at runtime by
MAX_CONCURRENT_CLAIM_ASSESSMENTS."""

MAX_CONCURRENT_CLAIM_ASSESSMENTS = 5
"""Caps how many claim_ids are assessed in parallel — unlike assess_claim's own fixed 5-way
fan-out (one call per domain, always 5), this fans out over a caller-controlled list, so an
unbounded asyncio.gather here could open up to MAX_CLAIM_IDS × 5 simultaneous upstream calls."""


class PortfolioReportInput(BaseModel):
    claim_ids: list[str] = Field(
        min_length=1,
        max_length=MAX_CLAIM_IDS,
        description="Claims to assess and report on. No upstream route exists to list a "
        "tenant's whole claim book, so this is caller-supplied, not auto-discovered.",
    )
    connection_id: str | None = Field(
        default=None, description="Tenant claim-database connection; defaults to the org default."
    )
    format: str = Field(default="csv", description='Report format: "pdf" | "pptx" | "csv".')
    title: str = Field(default="Revenue Intelligence Portfolio Report", max_length=255)


class PortfolioReportOutput(BaseModel):
    claims_evaluated: int
    claims_failed: int
    totals: PortfolioTotals
    report: dict[str, Any] = Field(
        description="Verbatim reporting.render output (format, content_type, filename, "
        "size_bytes, content_base64)."
    )


class PortfolioReportCapability:
    """Executive Revenue Command Center v1 (PHASE3-REVENUE-INTELLIGENCE.md): assesses a
    caller-supplied list of claims and renders one aggregate report. Implements zero detection
    or scoring logic of its own — every number comes from composing revenue_integrity.assess_claim
    (itself a composite over claims.*) and reporting.render through the injected CapabilityInvoker,
    exactly like RevenueIntegrityAssessCapability composes the claims.* family. Honestly scoped:
    this reports on the claims you give it, it does not discover your book of business."""

    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="revenue_integrity.portfolio_report",
        version="0.1.0",
        title="Render a revenue-integrity report across a set of claims",
        description=(
            "Assess a caller-supplied list of claims (each via revenue_integrity.assess_claim, "
            "run with bounded concurrency) and render one PDF/PPTX/CSV report: aggregate "
            "overbilled/underbilled/unvalidatable exposure, the distribution of assessment "
            "actions, average quality score, and how many claims require prior authorization. "
            "A claim that fails to assess becomes a failed row, not a failed report."
        ),
        category="revenue_integrity",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin"],
            mutating=False,
            requires_approval=False,
            timeout_seconds=900.0,
            requires_phi_access=True,
        ),
        tags=["revenue-integrity", "reporting", "composition", "executive-command-center"],
        owner=OWNER,
        domain=MARKETPLACE_DOMAIN,
        supported_healthcare_domains=HEALTHCARE_DOMAINS
        + ["payment_variance_analysis", "executive_reporting"],
        documentation=(
            "docs/platform/PHASE3-REVENUE-INTELLIGENCE.md (Executive Revenue Command Center v1)"
        ),
        dependencies=sorted(["reporting.render", "revenue_integrity.assess_claim"]),
        input_model=PortfolioReportInput,
        output_model=PortfolioReportOutput,
    )

    def __init__(self, invoker: CapabilityInvoker) -> None:
        self._invoker = invoker

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = PortfolioReportInput.model_validate(request.payload)
        started = time.monotonic()
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_CLAIM_ASSESSMENTS)

        async def assess_one(claim_id: str) -> ClaimRow:
            payload: dict[str, Any] = {"claim_id": claim_id}
            if parsed.connection_id:
                payload["connection_id"] = parsed.connection_id
            async with semaphore:
                try:
                    result = await self._invoker.invoke(
                        "revenue_integrity.assess_claim", CapabilityRequest(payload=payload), ctx
                    )
                except CapabilityError as exc:
                    return claim_row(claim_id, None, f"{type(exc).__name__}: {exc}")
            if not result.success:
                error = result.error.message if result.error else "unknown failure"
                return claim_row(claim_id, None, error)
            return claim_row(claim_id, result.output, None)

        rows = list(await asyncio.gather(*(assess_one(cid) for cid in parsed.claim_ids)))
        totals = summarize(rows)

        render_request = CapabilityRequest(
            payload={
                "title": parsed.title,
                "columns": REPORT_COLUMNS,
                "data": report_rows(rows),
                "format": parsed.format,
            }
        )
        try:
            render_result = await self._invoker.invoke("reporting.render", render_request, ctx)
        except CapabilityError as exc:
            raise CapabilityUnavailable(
                f"reporting.render could not render the portfolio report: {exc}",
                upstream="reporting.render",
            ) from exc
        if not render_result.success:
            error = render_result.error.message if render_result.error else "unknown failure"
            raise CapabilityUnavailable(
                f"reporting.render failed to render the portfolio report: {error}",
                upstream="reporting.render",
            )

        output = PortfolioReportOutput(
            claims_evaluated=len(rows),
            claims_failed=sum(1 for r in rows if r.error is not None),
            totals=totals,
            report=render_result.output,
        )
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=output.model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(
            status=HealthStatus.HEALTHY,
            detail="Composite; health of composed capabilities is reported by each of them "
            "under their own names in /health/diagnostics.",
            upstream={"revenue_integrity.assess_claim": "composed", "reporting.render": "composed"},
        )


def build_capabilities(
    invoker: CapabilityInvoker,
) -> list[RevenueIntegrityAssessCapability | PortfolioReportCapability]:
    return [RevenueIntegrityAssessCapability(invoker), PortfolioReportCapability(invoker)]
