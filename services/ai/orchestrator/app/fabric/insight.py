"""
Hivadox Insight & Recommendation Engine (Phase 2) — generalizes `executive.prioritize_claims_risk`'s
proven join/weight/rank pattern (`app/fabric/executive.py`) beyond insurance claims to any uploaded
operational dataset, and `collaboration.py`'s LLM-calling-capability shape beyond specialist
opinions to per-dataset findings.

Four capabilities, composed by the `insight.executive_briefing` workflow
(`app/fabric/workflows.py`) the same way `executive.claims_risk_briefing` composes its two:

    data.list_uploads (discover)
        -> insight.generate_findings, for_each dataset (fan-out)
            -> insight.prioritize_findings (pure merge/rank)
                -> insight.executive_summary (LLM synthesis)

`insight.generate_findings` takes `dataset_id` as a plain payload field, not a `connection_id`
override — a deliberate, load-bearing choice: the Composition Engine's `for_each` resolves a step's
`connection_id` once per STEP, not once per item (confirmed by reading
`shared/fabric/composition/engine.py`'s `_run_for_each_step`), so a capability meant to vary its
target dataset per for_each item must select it from the payload instead. This is why
`generate_findings` reads `structured_dataset_rows` directly rather than going through
`data.query_uploads`/`TabularConnector` (which selects its dataset via `connection_id` and could
not vary per for_each item).
"""

import json
import logging
import time
import uuid
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.database import async_session
from app.core.dashboard_analytics import entity_column
from app.core.discovery import run_discovery
from app.core.grounded_narration import qualify_long_format_rows, verify_narrated_identifiers
from app.core.dataset_queries import (
    count_distinct_column_values,
    list_dataset_columns,
    list_tenant_datasets,
    sample_dataset_rows,
    sample_entity_coverage,
)
from app.fabric.adapters import resolve_internal_tenant_id
from app.models.structured_dataset import StructuredDataset, StructuredDatasetRow
from app.providers.task_types import TaskType
from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityDomain,
    CapabilityExecutionFailed,
    CapabilityHealth,
    CapabilityPermissions,
    CapabilityRequest,
    CapabilityResult,
    HealthStatus,
    InvalidCapabilityInput,
    PermissionDenied,
    Stability,
)

logger = logging.getLogger("hiva.fabric.insight")

MAX_ROWS_FOR_FINDINGS = 200
"""Same bound TabularConnector's MAX_ROWS_FOR_LLM_ANSWER uses — uploaded datasets are typically
single-spreadsheet-sized, not a live production table."""

_FINDINGS_SAMPLE_SIZE = 50
"""How many of the (already MAX_ROWS_FOR_FINDINGS-bounded) fetched rows actually reach the LLM
prompt — smaller than MAX_ROWS_FOR_FINDINGS to bound prompt size/cost for a call made once per
dataset in a for-each fan-out (app/fabric/workflows.py's insight.executive_briefing), unlike
TabularConnector's single, on-demand query. Named so `execute()`'s sample-size disclosure and
`_generate()`'s own slicing can never silently drift apart."""

IMPACT_WEIGHT: dict[str, float] = {"critical": 100.0, "high": 75.0, "medium": 40.0, "low": 10.0}
"""Mirrors executive.py's ACTION_WEIGHT pattern — a single severity ordering every ranked finding
is scored against, not invented per call site."""


# ---------------------------------------------------------------------------
# data.list_uploads — the discover step
# ---------------------------------------------------------------------------

class ListUploadsInput(BaseModel):
    pass


class DatasetSummary(BaseModel):
    dataset_id: str
    display_name: str
    report_type: str
    row_count: int | None = None


class ListUploadsOutput(BaseModel):
    datasets: list[DatasetSummary] = Field(default_factory=list)


class ListUploadsCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="data.list_uploads",
        version="0.1.0",
        title="List a tenant's ready uploaded datasets",
        description=(
            "Lists this tenant's uploaded structured datasets that have finished ingesting — the "
            "discover step insight.executive_briefing fans out over. Uses the same query helper "
            "(app/core/dataset_queries.py) as GET /api/v2/data/uploads, so the two surfaces can "
            "never disagree on what 'a tenant's datasets' means."
        ),
        category="data",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin", "org_viewer"],
            mutating=False,
            requires_approval=False,
        ),
        tags=["hivadox", "upload-manager"],
        owner="hiva-composition-engine",
        domain=CapabilityDomain.DATA_INTELLIGENCE,
        supported_healthcare_domains=["analytics", "operations"],
        documentation="docs/platform/PHASE4-COMPOSITION-ENGINE.md (Hivadox Insight Engine)",
        input_model=ListUploadsInput,
        output_model=ListUploadsOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        started = time.monotonic()
        internal_tenant_id = await resolve_internal_tenant_id(ctx.tenant_id)

        datasets: list[DatasetSummary] = []
        if internal_tenant_id is not None:
            async with async_session() as session:
                rows = await list_tenant_datasets(session, uuid.UUID(internal_tenant_id))
            datasets = [
                DatasetSummary(
                    dataset_id=str(d.dataset_id),
                    display_name=d.display_name,
                    report_type=d.report_type or "other",
                    row_count=d.row_count,
                )
                for d in rows
                if d.status == "ready"
            ]

        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=ListUploadsOutput(datasets=datasets).model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail="Reads this host's own database; no upstream.")


# ---------------------------------------------------------------------------
# insight.generate_findings — the per-dataset fan-out
# ---------------------------------------------------------------------------

def _coverage_suffix(rows: list[dict], entity: str | None, total_entities: int | None) -> str:
    """", covering 37 of 1146 `Clinician Name` values" — the part of a sample caveat that carries
    the actual warning. A row-count caveat alone let four narrative answers describe one physician
    as though describing a health system while remaining, literally, true."""
    covered = sample_entity_coverage(rows, entity)
    if covered is None or not total_entities:
        return ""
    return f", covering {covered} of {total_entities} `{entity}` values"


class GenerateFindingsInput(BaseModel):
    dataset_id: str = Field(min_length=1)


class Finding(BaseModel):
    narrative: str
    impact_score: Literal["critical", "high", "medium", "low"]
    confidence: float = 0.0
    business_impact: str = ""
    clinical_impact: str = ""


class GenerateFindingsOutput(BaseModel):
    dataset_id: str
    display_name: str
    report_type: str
    findings: list[Finding] = Field(default_factory=list)


_FINDINGS_SYSTEM_PROMPT = (
    "You are a healthcare operations analyst reviewing one uploaded operational data file.\n"
    "Given the report type and row data, identify the most important findings — patterns, "
    "trends, risks, and notable numbers a hospital executive should know about.\n"
    "Every number you cite must be a value that appears literally, unmodified, in a single row of "
    "the data provided — never a number you compute, sum, average, or otherwise derive across "
    "multiple rows. This file may be long-format (one row = one metric for one entity, with many "
    "different metrics sharing the same generic value column) — do not combine values from "
    "DIFFERENT named metrics into one number, even if they look related; that produces a figure "
    "that exists nowhere in the real data. To describe a pattern across several rows, name each "
    "real value individually (e.g. 'X was 8.5 and Y was 12') rather than presenting a single "
    "combined figure that isn't actually in the data.\n"
    "Respond with ONLY a JSON object, no prose:\n"
    '{"findings": [{"narrative": "<one or two sentences, referencing real numbers from the '
    'data>", "impact_score": "critical"|"high"|"medium"|"low", "confidence": <0.0-1.0>, '
    '"business_impact": "<short phrase>", "clinical_impact": "<short phrase, or empty string if '
    'not clinically relevant>"}]}\n'
    "Identify at most 5 findings. If the data shows nothing noteworthy, return an empty findings "
    "list rather than inventing one — never force a finding that isn't really there."
)
"""Real bug found live (M&E field-test simulation, 2026-08-09): a long-format upload's executive
briefing reported "129.6 hours per day logged in the EHR" — a figure that exists nowhere in the
underlying data (the same conversation's direct data.query_uploads answer, for the one metric that
IS actually 'hours in the inbox per day', was 8.51). No arithmetic guardrail existed anywhere in
this prompt; the LLM was free to sum/average/combine values across unrelated named metrics into a
plausible-sounding but fabricated total. The explicit "never derive across multiple rows" + "long-
format" instructions above target that failure mode specifically — the same "ground it in only
what's literally there" discipline data.query_uploads's own prompt already applies, extended to
also forbid CROSS-ROW arithmetic, which query_uploads's simpler single-answer shape never risked."""


class GenerateFindingsCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="insight.generate_findings",
        version="0.1.0",
        title="Generate narrative findings for one uploaded dataset",
        description=(
            "Reads an uploaded dataset's rows and produces LLM-narrated findings, each tagged "
            "with an impact score, confidence, and business/clinical impact. Takes dataset_id as "
            "a plain payload field (not a connection_id override) so it composes with for_each "
            "across a tenant's whole dataset list — see insight.executive_briefing."
        ),
        category="insight",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin", "org_viewer"],
            mutating=False,
            requires_approval=False,
            requires_phi_access=True,
        ),
        tags=["hivadox", "insight-engine", "upload-manager"],
        owner="hiva-composition-engine",
        domain=CapabilityDomain.REPORTING_ANALYTICS,
        supported_healthcare_domains=["analytics", "operations"],
        documentation="docs/platform/PHASE4-COMPOSITION-ENGINE.md (Hivadox Insight Engine)",
        input_model=GenerateFindingsInput,
        output_model=GenerateFindingsOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = GenerateFindingsInput.model_validate(request.payload)
        started = time.monotonic()

        internal_tenant_id = await resolve_internal_tenant_id(ctx.tenant_id)
        if internal_tenant_id is None:
            raise PermissionDenied(
                f"Tenant {ctx.tenant_id!r} is not registered with this service.", tenant_id=ctx.tenant_id
            )
        tenant_uuid = uuid.UUID(internal_tenant_id)

        try:
            dataset_uuid = uuid.UUID(parsed.dataset_id)
        except ValueError:
            raise InvalidCapabilityInput(f"{parsed.dataset_id!r} is not a valid dataset id.")

        async with async_session() as session:
            dataset = await session.get(StructuredDataset, dataset_uuid)
            # Deliberately worded identically whether the dataset doesn't exist or belongs to
            # another tenant — same convention as structured_dataset_correction.py.
            if dataset is None or dataset.tenant_id != tenant_uuid:
                raise InvalidCapabilityInput(f"Dataset {parsed.dataset_id!r} does not exist.")

            # Spread across the whole file, not its opening. Live (2026-08-10, analyst field
            # test): the first rows of a long-format export are all one entity, so this capability
            # answered "what are the highest-performing clinicians doing differently?" with "the
            # data only describes one clinician's activity" — an accurate description of the first
            # 50 rows and a false one of the 151,244-row, 1,146-clinician dataset it was reading.
            rows, _ = await sample_dataset_rows(session, dataset_uuid, MAX_ROWS_FOR_FINDINGS)
            columns = await list_dataset_columns(session, dataset_uuid)
            entity = entity_column(list(columns))
            total_entities = (
                await count_distinct_column_values(session, dataset_uuid, entity) if entity else None
            )
            # Preferred over narrating a sample whenever the dataset's shape supports it: real
            # cohort contrasts over EVERY row, rather than observations about whichever handful of
            # entities the sample happened to include. Live, the sampled path answered "the five
            # most important things to tell a hospital operations leader" with five facts about
            # five individual clinicians, and "which high-performing practices are worth
            # spreading?" with a claim that the dataset contained no high performers at all.
            discovery = await run_discovery(session, dataset, list(columns))

        display_name = dataset.display_name
        report_type = dataset.report_type or "other"

        if discovery is not None:
            # A whole-dataset result needs no sample caveat, and adding LLM-narrated per-row
            # observations beside it would put anecdote and evidence on the same footing.
            return CapabilityResult(
                success=True,
                capability=self.descriptor.name,
                version=self.descriptor.version,
                execution_ms=int((time.monotonic() - started) * 1000),
                correlation_id=ctx.correlation_id,
                output=GenerateFindingsOutput(
                dataset_id=str(dataset_uuid), display_name=display_name, report_type=report_type,
                findings=[Finding(
                    narrative=discovery, impact_score="high", confidence=1.0,
                    business_impact="whole-dataset cohort analysis",
                    clinical_impact="",
                )],
                ).model_dump(),
            )

        findings = await self._generate(
            display_name, report_type, rows,
            metric_name_column=dataset.metric_name_column,
            metric_value_column=dataset.metric_value_column,
        )
        # Same identity guard the sample+narrate path uses: a finding that names an entity absent
        # from the rows it was generated from is not a weak finding, it is a fictional one.
        findings = [
            f.model_copy(update={"narrative": verify_narrated_identifiers(f.narrative, rows)})
            for f in findings
        ]

        # Deterministic, code-authored — not left to the LLM to mention, matching the same
        # reasoning as TabularConnector's own sample caveat (app/tools/connectors/tabular.py):
        # a caveat only present when an LLM chooses to foreground it is not reliable. `sample`
        # inside `_generate` truncates further than `rows` (50, not MAX_ROWS_FOR_FINDINGS=200);
        # `dataset.row_count` is the TRUE total, not bounded by either cap.
        sample_size = min(len(rows), _FINDINGS_SAMPLE_SIZE)
        if dataset.row_count and dataset.row_count > sample_size:
            findings.append(
                Finding(
                    narrative=(
                        f"These findings are drawn from a sample of {sample_size} of "
                        f"{dataset.row_count} total rows, spread evenly across this dataset"
                        f"{_coverage_suffix(rows[:sample_size], entity, total_entities)} — "
                        "patterns beyond the sample, and any dataset-wide totals or averages, "
                        "are not reflected here."
                    ),
                    impact_score="medium",
                    confidence=1.0,
                    business_impact="data completeness",
                    clinical_impact="",
                )
            )

        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=GenerateFindingsOutput(
                dataset_id=str(dataset.dataset_id),
                display_name=display_name,
                report_type=report_type,
                findings=findings,
            ).model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def _generate(
        self, display_name: str, report_type: str, rows: list[dict],
        *, metric_name_column: str | None = None, metric_value_column: str | None = None,
    ) -> list[Finding]:
        from app.providers.model_router import get_model_router

        # Same structural prevention the sample+narrate path uses: with no generic value column
        # left, pooling across unrelated metrics is not expressible. The prompt below has warned
        # against exactly that since the "129.6 hours per day" incident and it still did not hold —
        # live (2026-08-10) this path reported a cohort closing appointments at "14.51 vs 1.10",
        # a 13x claim about a metric that is a PROPORTION and cannot exceed 1.
        sample = qualify_long_format_rows(
            rows[:_FINDINGS_SAMPLE_SIZE], metric_name_column, metric_value_column
        )
        user_content = (
            f"Report: {display_name}\nReport type: {report_type}\nRow count: {len(rows)}\n"
            f"Sample rows:\n{json.dumps(sample)}"
        )
        try:
            router = get_model_router()
            response = await router.chat_with_usage(
                [
                    {"role": "system", "content": _FINDINGS_SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                task=TaskType.REASONING,
                temperature=0.0,
            )
            parsed = json.loads(response.content)
            return [Finding.model_validate(f) for f in parsed.get("findings", [])]
        except Exception as exc:  # noqa: BLE001 — becomes one clear capability failure, matching collaboration.py's _call_specialist
            raise CapabilityExecutionFailed(f"Finding generation failed for {display_name!r}: {exc!r}") from exc

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail="Reads this host's own database; no upstream.")


# ---------------------------------------------------------------------------
# insight.prioritize_findings — pure merge/rank, generalizing prioritize_claims_risk
# ---------------------------------------------------------------------------

class PrioritizeFindingsInput(BaseModel):
    dataset_findings: list[dict[str, Any]] = Field(
        default_factory=list,
        description="An insight.generate_findings for-each step's .items rows verbatim "
        "({item, output, error} per dataset).",
    )


class RankedFinding(BaseModel):
    dataset_id: str
    display_name: str
    report_type: str
    narrative: str
    impact_score: str
    confidence: float
    business_impact: str
    clinical_impact: str
    priority_score: float


class PrioritizeFindingsOutput(BaseModel):
    ranked_findings: list[RankedFinding] = Field(default_factory=list)
    count: int = 0


def _dataset_id_of(row: dict[str, Any]) -> str | None:
    """Same reasoning as executive.py's _claim_id_of: the for-each row's own `item` is the
    reliable join key — `output` is None on a failed item, but `item` is always present."""
    item = row.get("item") or {}
    return item.get("dataset_id")


def prioritize_findings(dataset_findings: list[dict[str, Any]]) -> PrioritizeFindingsOutput:
    """Flattens every dataset's findings into one list and ranks descending by a deterministic
    `priority_score` (impact-tier weight, confidence breaking ties within a tier), tiebroken by
    dataset_id. A dataset whose finding-generation failed is still surfaced — same "absence of
    evidence is never evidence of cleanliness" doctrine executive.py's REVENUE_ERROR_WEIGHT
    documents — as a medium-priority "could not analyze" row, not silently dropped."""
    rows: list[RankedFinding] = []

    for row in dataset_findings:
        dataset_id = _dataset_id_of(row)
        if not dataset_id:
            continue

        error = row.get("error")
        if error:
            rows.append(
                RankedFinding(
                    dataset_id=dataset_id,
                    display_name=dataset_id,
                    report_type="unknown",
                    narrative=f"Could not analyze this dataset: {error}",
                    impact_score="medium",
                    confidence=0.0,
                    business_impact="data unavailable",
                    clinical_impact="",
                    priority_score=IMPACT_WEIGHT["medium"],
                )
            )
            continue

        output = row.get("output") or {}
        display_name = output.get("display_name", dataset_id)
        report_type = output.get("report_type", "other")
        for finding in output.get("findings", []):
            impact = finding.get("impact_score", "low")
            weight = IMPACT_WEIGHT.get(impact, IMPACT_WEIGHT["low"])
            confidence = finding.get("confidence") or 0.0
            rows.append(
                RankedFinding(
                    dataset_id=dataset_id,
                    display_name=display_name,
                    report_type=report_type,
                    narrative=finding.get("narrative", ""),
                    impact_score=impact,
                    confidence=confidence,
                    business_impact=finding.get("business_impact", ""),
                    clinical_impact=finding.get("clinical_impact", ""),
                    priority_score=weight + confidence * 5,
                )
            )

    rows.sort(key=lambda r: (-r.priority_score, r.dataset_id))
    return PrioritizeFindingsOutput(ranked_findings=rows, count=len(rows))


class PrioritizeFindingsCapability:
    """Thin wrapper around prioritize_findings — no upstream, no I/O, unit-testable standalone,
    same posture as executive.py's PrioritizeClaimsRiskCapability."""

    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="insight.prioritize_findings",
        version="0.1.0",
        title="Rank findings across a tenant's datasets by impact",
        description=(
            "Flattens an insight.generate_findings for-each fan-out into one descending-ranked "
            "list of findings across every uploaded dataset, so a caller sees what's most worth "
            "attention today without reading dataset-by-dataset."
        ),
        category="insight",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin", "org_viewer"],
            mutating=False,
            requires_approval=False,
        ),
        tags=["hivadox", "insight-engine", "prioritization"],
        owner="hiva-composition-engine",
        domain=CapabilityDomain.REPORTING_ANALYTICS,
        supported_healthcare_domains=["analytics", "operations"],
        documentation="docs/platform/PHASE4-COMPOSITION-ENGINE.md (Hivadox Insight Engine)",
        input_model=PrioritizeFindingsInput,
        output_model=PrioritizeFindingsOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = PrioritizeFindingsInput.model_validate(request.payload)
        started = time.monotonic()
        output = prioritize_findings(parsed.dataset_findings)
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=output.model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail="Pure computation; no upstream.")


# ---------------------------------------------------------------------------
# insight.executive_summary — LLM synthesis over the ranked list
# ---------------------------------------------------------------------------

class ExecutiveSummaryInput(BaseModel):
    ranked_findings: list[dict[str, Any]] = Field(
        default_factory=list, description="insight.prioritize_findings' ranked_findings output verbatim."
    )


class ExecutiveSummary(BaseModel):
    overview: str
    top_findings: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    expected_impact: str


_SUMMARY_SYSTEM_PROMPT = (
    "You are writing an executive summary for hospital leadership from a ranked list of findings "
    "across their uploaded operational data.\n"
    "Respond with ONLY a JSON object, no prose:\n"
    '{"overview": "<2-3 sentence overview>", "top_findings": ["<finding>", ...], "risks": '
    '["<risk>", ...], "recommendations": ["<actionable recommendation>", ...], "expected_impact": '
    '"<1-2 sentences on expected impact if recommendations are followed>"}\n'
    "Ground every statement in the findings provided — never invent a finding that isn't in the input."
)


def _grounded(summary: "ExecutiveSummary", ranked_findings: list[dict[str, Any]]) -> "ExecutiveSummary":
    """Two corrections, both for the same defect: a model re-describing numbers it was handed.

    `top_findings` is REPLACED with the findings' own code-authored narratives rather than the
    model's rewrite of them. Those sentences were built from the computed values by
    `generate_findings`, so restating them can only lose the binding between a number and the
    metric it belongs to — which is exactly what happened live (2026-08-13): asked for the
    headline story, the summariser wrote "those entities average 14.5 appointments closed in 1-2
    days" when 14.51 was that cohort's secure-chat messages per appointment and "appointments
    closed in 1-2 days" was the cohort's DEFINITION. Every digit was real; the sentence was false.

    The remaining free prose — overview, risks, recommendations, impact — is genuinely the model's
    to write, so it is checked instead of replaced: `verify_narrated_numbers` re-attaches every
    figure to the finding it came from and discloses any that don't match, in the same
    never-silently-edit posture `verify_narrated_identifiers` already uses for identity."""
    from app.core.grounded_narration import verify_narrated_numbers

    sources = [str(f.get("narrative", "")) for f in ranked_findings if f.get("narrative")]
    if not sources:
        return summary

    verified = summary.model_copy(update={"top_findings": sources[: len(summary.top_findings) or 5]})

    prose = "\n".join(
        [verified.overview, *verified.risks, *verified.recommendations, verified.expected_impact]
    )
    _, problems = verify_narrated_numbers(prose, sources)
    if problems:
        listed = "; ".join(dict.fromkeys(problems))
        logger.warning("Executive summary prose failed numeric grounding: %s", listed)
        verified = verified.model_copy(update={
            "overview": verified.overview
            + "\n\n⚠️ Some figures in this summary could not be matched to the findings they came "
            f"from ({listed}). The findings listed below are computed and correct; treat the "
            "surrounding wording as unreliable for any number that matters."
        })
    return verified


class ExecutiveSummaryCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="insight.executive_summary",
        version="0.1.0",
        title="Synthesize a ranked findings list into an executive summary",
        description=(
            "Turns insight.prioritize_findings' ranked list into an executive-ready summary: "
            "overview, top findings, risks, recommendations, and expected impact — grounded in "
            "the findings actually provided, never inventing one."
        ),
        category="insight",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin", "org_viewer"],
            mutating=False,
            requires_approval=False,
        ),
        tags=["hivadox", "insight-engine", "executive-summary"],
        owner="hiva-composition-engine",
        domain=CapabilityDomain.REPORTING_ANALYTICS,
        supported_healthcare_domains=["analytics", "operations"],
        documentation="docs/platform/PHASE4-COMPOSITION-ENGINE.md (Hivadox Insight Engine)",
        input_model=ExecutiveSummaryInput,
        output_model=ExecutiveSummary,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = ExecutiveSummaryInput.model_validate(request.payload)
        started = time.monotonic()

        if not parsed.ranked_findings:
            output = ExecutiveSummary(
                overview="No findings to summarize — no data has been analyzed yet.",
                expected_impact="",
            )
        else:
            output = await self._summarize(parsed.ranked_findings)

        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=output.model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def _summarize(self, ranked_findings: list[dict[str, Any]]) -> ExecutiveSummary:
        from app.providers.model_router import get_model_router

        user_content = f"Ranked findings:\n{json.dumps(ranked_findings[:30])}"
        try:
            router = get_model_router()
            response = await router.chat_with_usage(
                [
                    {"role": "system", "content": _SUMMARY_SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                task=TaskType.REASONING,
                temperature=0.0,
            )
            parsed_json = json.loads(response.content)
            summary = ExecutiveSummary.model_validate(parsed_json)
            return _grounded(summary, ranked_findings)
        except Exception as exc:  # noqa: BLE001 — becomes one clear capability failure, matching collaboration.py's synthesize_opinions
            raise CapabilityExecutionFailed(f"Executive summary synthesis failed: {exc!r}") from exc

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail="No upstream; calls this host's own LLM provider.")


# ---------------------------------------------------------------------------
# insight.compare_periods — Phase 4 Trend Analysis
# ---------------------------------------------------------------------------

class ComparePeriodsInput(BaseModel):
    findings_a: dict[str, Any] = Field(
        ..., description="An insight.generate_findings output for the earlier period."
    )
    findings_b: dict[str, Any] = Field(
        ..., description="An insight.generate_findings output for the later period."
    )


class PeriodComparison(BaseModel):
    what_improved: list[str] = Field(default_factory=list)
    what_declined: list[str] = Field(default_factory=list)
    narrative: str
    confidence: float = 0.0


_COMPARE_PERIODS_SYSTEM_PROMPT = (
    "You compare two periods of the same kind of healthcare operational report and explain what "
    "changed.\n"
    "Respond with ONLY a JSON object, no prose:\n"
    '{"what_improved": ["<short statement>", ...], "what_declined": ["<short statement>", ...], '
    '"narrative": "<2-3 sentences explaining what changed and why, if inferable>", "confidence": '
    "<0.0-1.0>}\n"
    "Ground every statement in the findings provided for both periods — never invent a change "
    "that isn't supported by them. If nothing meaningfully changed, say so honestly in the "
    "narrative rather than inventing a change."
)


class ComparePeriodsCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="insight.compare_periods",
        version="0.1.0",
        title="Compare findings from two periods and narrate what changed",
        description=(
            "Takes two insight.generate_findings outputs (e.g. this month vs last month) and "
            "narrates what improved, what declined, and why — not just two separate reports "
            "placed side by side. Reuses generate_findings' own per-period analysis rather than "
            "re-deriving it from raw rows."
        ),
        category="insight",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin", "org_viewer"],
            mutating=False,
            requires_approval=False,
        ),
        tags=["hivadox", "insight-engine", "trend-analysis"],
        owner="hiva-composition-engine",
        domain=CapabilityDomain.REPORTING_ANALYTICS,
        supported_healthcare_domains=["analytics", "operations"],
        documentation="docs/platform/PHASE4-COMPOSITION-ENGINE.md (Hivadox Insight Engine)",
        input_model=ComparePeriodsInput,
        output_model=PeriodComparison,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = ComparePeriodsInput.model_validate(request.payload)
        started = time.monotonic()
        comparison = await self._compare(parsed.findings_a, parsed.findings_b)
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=comparison.model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def _compare(self, findings_a: dict[str, Any], findings_b: dict[str, Any]) -> PeriodComparison:
        from app.providers.model_router import get_model_router

        user_content = (
            f"Period A ({findings_a.get('display_name', 'unknown')}):\n"
            f"{json.dumps(findings_a.get('findings', []))}\n\n"
            f"Period B ({findings_b.get('display_name', 'unknown')}):\n"
            f"{json.dumps(findings_b.get('findings', []))}"
        )
        try:
            router = get_model_router()
            response = await router.chat_with_usage(
                [
                    {"role": "system", "content": _COMPARE_PERIODS_SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                task=TaskType.REASONING,
                temperature=0.0,
            )
            parsed_json = json.loads(response.content)
            return PeriodComparison.model_validate(parsed_json)
        except Exception as exc:  # noqa: BLE001 — becomes one clear capability failure, matching collaboration.py's synthesize_opinions
            raise CapabilityExecutionFailed(f"Period comparison failed: {exc!r}") from exc

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail="No upstream; calls this host's own LLM provider.")


# ---------------------------------------------------------------------------
# insight.correlate_datasets — Phase 5 Multi-File / Cross-Dataset Reasoning
# ---------------------------------------------------------------------------

class CorrelateDatasetsInput(BaseModel):
    dataset_findings: list[dict[str, Any]] = Field(
        ...,
        description="2+ insight.generate_findings outputs — one per dataset being correlated "
        "(e.g. Epic Signal, HR, Finance for the same period).",
    )


class DatasetCorrelation(BaseModel):
    correlation: str
    """The one core cross-dataset conclusion — e.g. "Increased after-hours documentation is
    correlated with overtime growth and declining revenue." Empty string if no real correlation
    is supported by the findings, never a forced one."""
    supporting_evidence: list[str] = Field(default_factory=list)
    confidence: float = 0.0
    caveat: str = ""
    """An honest statement of what this does NOT prove — correlation vs causation, small sample,
    confounding factors. Always populated when `correlation` is non-empty."""


_CORRELATE_DATASETS_SYSTEM_PROMPT = (
    "You look across findings from MULTIPLE DIFFERENT operational datasets for the same "
    "healthcare organization over roughly the same period (e.g. documentation time, staffing/HR, "
    "finance) and identify whether there is a real, evidence-grounded correlation connecting "
    "them — not just a list of unrelated facts.\n"
    "Respond with ONLY a JSON object, no prose:\n"
    '{"correlation": "<one sentence naming the cross-dataset pattern, or an empty string if none '
    'is supported>", "supporting_evidence": ["<finding this draws on>", ...], "confidence": '
    '<0.0-1.0>, "caveat": "<what this does NOT prove — correlation vs causation, small sample, '
    'confounders>"}\n'
    "Never silently blend or average the datasets' findings into a vague generality — name the "
    "specific pattern connecting them, the same way you would name a disagreement rather than "
    "averaging it away. If the findings genuinely don't support a cross-dataset correlation, say "
    "so honestly with an empty correlation string rather than forcing one."
)


class CorrelateDatasetsCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="insight.correlate_datasets",
        version="0.1.0",
        title="Correlate findings across multiple different datasets",
        description=(
            "Takes findings from 2 or more different uploaded datasets (e.g. Epic Signal + HR + "
            "Finance) and identifies one real, evidence-grounded cross-dataset correlation — "
            "'documentation up + overtime up + revenue down -> one narrative' — rather than "
            "listing separate reports side by side. Distinct from insight.compare_periods, which "
            "compares the SAME kind of report across time; this correlates DIFFERENT kinds of "
            "reports at roughly the same time."
        ),
        category="insight",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin", "org_viewer"],
            mutating=False,
            requires_approval=False,
        ),
        tags=["hivadox", "insight-engine", "cross-dataset-reasoning"],
        owner="hiva-composition-engine",
        domain=CapabilityDomain.REPORTING_ANALYTICS,
        supported_healthcare_domains=["analytics", "operations"],
        documentation="docs/platform/PHASE4-COMPOSITION-ENGINE.md (Hivadox Insight Engine)",
        input_model=CorrelateDatasetsInput,
        output_model=DatasetCorrelation,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = CorrelateDatasetsInput.model_validate(request.payload)
        started = time.monotonic()

        # dataset_findings arrives as a for-each aggregate's .items rows (see
        # insight.compare_datasets workflow) — {item, output, error} per dataset, same shape
        # insight.prioritize_findings already handles. Extract the real GenerateFindingsOutput
        # dicts, skipping any dataset whose finding-generation failed (surfaced via
        # supporting_evidence, not silently dropped).
        usable: list[dict[str, Any]] = []
        skipped: list[str] = []
        for row in parsed.dataset_findings:
            if row.get("error"):
                item = row.get("item") or {}
                skipped.append(str(item.get("dataset_id", "unknown")))
                continue
            output = row.get("output")
            if output:
                usable.append(output)

        if len(usable) < 2:
            output_model = DatasetCorrelation(
                correlation="",
                confidence=0.0,
                caveat=f"Fewer than 2 datasets had usable findings to correlate (skipped: {skipped}).",
            )
        else:
            output_model = await self._correlate(usable, skipped)

        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=output_model.model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def _correlate(self, dataset_findings: list[dict[str, Any]], skipped: list[str]) -> DatasetCorrelation:
        from app.providers.model_router import get_model_router

        sections = []
        for findings in dataset_findings:
            sections.append(
                f"Dataset: {findings.get('display_name', 'unknown')} "
                f"({findings.get('report_type', 'other')})\n{json.dumps(findings.get('findings', []))}"
            )
        user_content = "\n\n".join(sections)

        try:
            router = get_model_router()
            response = await router.chat_with_usage(
                [
                    {"role": "system", "content": _CORRELATE_DATASETS_SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                task=TaskType.REASONING,
                temperature=0.0,
            )
            parsed_json = json.loads(response.content)
            result = DatasetCorrelation.model_validate(parsed_json)
            if skipped and result.caveat:
                result.caveat = f"{result.caveat} (also skipped, no usable findings: {skipped})"
            elif skipped:
                result.caveat = f"Skipped, no usable findings: {skipped}"
            return result
        except Exception as exc:  # noqa: BLE001 — becomes one clear capability failure, matching collaboration.py's synthesize_opinions
            raise CapabilityExecutionFailed(f"Dataset correlation failed: {exc!r}") from exc

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail="No upstream; calls this host's own LLM provider.")


def build_capabilities() -> list[Any]:
    return [
        ListUploadsCapability(),
        GenerateFindingsCapability(),
        PrioritizeFindingsCapability(),
        ExecutiveSummaryCapability(),
        ComparePeriodsCapability(),
        CorrelateDatasetsCapability(),
    ]
