"""
Multi-Agent Collaboration — two independent LLM personas (`collaboration.clinical_specialist_opinion`,
`collaboration.revenue_specialist_opinion`) reason independently over the same case, and a third
(`collaboration.synthesize_opinions`) reconciles their findings into one recommendation, explicitly
naming agreement and disagreement rather than silently averaging them.

Distinct from what already exists in this codebase:
  - `for_each` (shared/fabric/composition/engine.py) is parallel *tool* invocation over data items
    with the SAME logic, never independent reasoning threads.
  - `executive.prioritize_claims_risk` (app/fabric/executive.py) merges two capability outputs with
    pure, deterministic scoring — no LLM call at all.
  - Every other capability in this codebase is connector-backed or pure computation. These three are
    the FIRST capabilities whose own `execute()` makes an LLM call (`get_model_router()` +
    `chat_with_usage`, `TaskType.REASONING`) — previously that pattern only existed at the graph-node
    level (`app/graph/nodes/_capability_selection.py`). No new plumbing was needed for this: the
    model router is a plain singleton, and `CapabilityContext` carries nothing LLM-specific — but
    it's a genuine first, worth naming explicitly the way `executive.py`'s own docstring names its
    own novelty ("the first no-upstream capability").

Like `executive.py`, these live directly in `app/fabric/` rather than a separate installable
package: pure orchestration-layer reasoning over other capabilities' already-real outputs, with no
upstream of their own to health-check beyond the in-process model router.

Malformed/failed LLM output raises `CapabilityExecutionFailed` — same "any parse/LLM failure must
not silently fabricate a result" posture `_capability_selection.py` takes (there it degrades to a
`kind="none"` fallback because a conversational turn always needs SOME response; here, inside a
workflow step, the Composition Engine's own retry/failed-step handling is the correct place for
that decision, so this raises rather than inventing a second silent-fallback policy).
"""

import json
import logging
import time
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, Field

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
    Stability,
)

logger = logging.getLogger("hiva.fabric.collaboration")


class SpecialistOpinion(BaseModel):
    specialist: Literal["clinical", "revenue"]
    concern_level: Literal["low", "medium", "high"]
    summary: str
    key_points: list[str] = Field(default_factory=list)
    confidence: float = 0.0


async def _call_specialist(
    *, system_prompt: str, user_content: str, specialist: Literal["clinical", "revenue"]
) -> SpecialistOpinion:
    """Shared LLM-call plumbing for both specialist capabilities — same
    `get_model_router().chat_with_usage(..., task=TaskType.REASONING)` + `json.loads` convention
    `_capability_selection.py` already uses, applied inside a capability's `execute()` for the
    first time (see module docstring)."""
    from app.providers.model_router import get_model_router

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]
    try:
        router = get_model_router()
        response = await router.chat_with_usage(messages, task=TaskType.REASONING, temperature=0.0)
        parsed = json.loads(response.content)
        return SpecialistOpinion.model_validate({**parsed, "specialist": specialist})
    except Exception as exc:  # noqa: BLE001 — any parse/LLM failure becomes one clear capability failure
        raise CapabilityExecutionFailed(f"{specialist} specialist opinion failed: {exc!r}") from exc


_OPINION_JSON_SHAPE = """Respond with ONLY a JSON object, no prose, matching this shape:
{"concern_level": "low"|"medium"|"high", "summary": "<one or two sentences>", \
"key_points": ["<short point>", ...], "confidence": <0.0-1.0>}"""


# ---------------------------------------------------------------------------
# collaboration.clinical_specialist_opinion
# ---------------------------------------------------------------------------

_CLINICAL_SYSTEM_PROMPT = f"""You are a clinical documentation specialist reviewing a patient \
encounter note. You are given the note's text and a list of clinical concepts already extracted \
from it by a real NLP pipeline (each carrying whether it was negated, and its temporality — \
current/historical/hypothetical/family — and attribution — patient/family_member/other; trust \
these fields, they come from a real negation/context algorithm, not from you).

Judge documentation quality and clinical risk from these findings alone: is anything ambiguous, \
under-documented, or contradictory? Do NOT invent findings not present in the extracted concepts \
or note text.

{_OPINION_JSON_SHAPE}"""


class ClinicalSpecialistOpinionInput(BaseModel):
    clinical_note: str = Field(min_length=1)
    extracted_concepts: list[dict[str, Any]] = Field(
        default_factory=list,
        description="A cdi.extract_concepts output's .concepts list, verbatim.",
    )


class SpecialistOpinionOutput(BaseModel):
    opinion: SpecialistOpinion


class ClinicalSpecialistOpinionCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="collaboration.clinical_specialist_opinion",
        version="0.1.0",
        title="Clinical documentation specialist's independent opinion on a case",
        description=(
            "One LLM persona reasoning as a clinical documentation specialist over a note's real "
            "extracted concepts (negation/temporality/attribution-aware). Reasons independently — "
            "does not see any revenue/billing signal. Part of collaboration.case_review's "
            "parallel-specialist pattern."
        ),
        category="collaboration",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin", "org_viewer"], mutating=False, requires_approval=False
        ),
        tags=["multi-agent", "clinical", "specialist-opinion"],
        owner="hiva-composition-engine",
        domain=CapabilityDomain.COLLABORATIVE_INTELLIGENCE,
        supported_healthcare_domains=["clinical_documentation_improvement"],
        documentation="docs/platform/PHASE4-COMPOSITION-ENGINE.md (Multi-Agent Collaboration)",
        input_model=ClinicalSpecialistOpinionInput,
        output_model=SpecialistOpinionOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = ClinicalSpecialistOpinionInput.model_validate(request.payload)
        started = time.monotonic()
        user_content = json.dumps(
            {"clinical_note": parsed.clinical_note, "extracted_concepts": parsed.extracted_concepts}
        )
        opinion = await _call_specialist(
            system_prompt=_CLINICAL_SYSTEM_PROMPT, user_content=user_content, specialist="clinical"
        )
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=SpecialistOpinionOutput(opinion=opinion).model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail="No upstream beyond the model router.")


# ---------------------------------------------------------------------------
# collaboration.revenue_specialist_opinion
# ---------------------------------------------------------------------------

_REVENUE_SYSTEM_PROMPT = f"""You are a revenue integrity specialist reviewing a claim. You are \
given the claim id and a real revenue-integrity assessment already computed for it (an action — \
REJECT/RECOVER_OVERBILLING/REVIEW/APPROVE — with a rationale trail from real domain checks; trust \
this, it comes from real deterministic rules, not from you).

Judge billing/revenue risk from this assessment alone: what is the actual financial exposure, and \
what would you tell a biller to do next? Do NOT invent findings not present in the assessment.

{_OPINION_JSON_SHAPE}"""


class RevenueSpecialistOpinionInput(BaseModel):
    claim_id: str = Field(min_length=1)
    revenue_assessment: dict[str, Any] = Field(
        default_factory=dict,
        description="A revenue_integrity.assess_claim output's .assessment field, verbatim.",
    )


class RevenueSpecialistOpinionCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="collaboration.revenue_specialist_opinion",
        version="0.1.0",
        title="Revenue integrity specialist's independent opinion on a case",
        description=(
            "One LLM persona reasoning as a revenue integrity specialist over a claim's real "
            "revenue_integrity.assess_claim assessment. Reasons independently — does not see any "
            "clinical signal. Part of collaboration.case_review's parallel-specialist pattern."
        ),
        category="collaboration",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin", "org_viewer"], mutating=False, requires_approval=False
        ),
        tags=["multi-agent", "revenue", "specialist-opinion"],
        owner="hiva-composition-engine",
        domain=CapabilityDomain.COLLABORATIVE_INTELLIGENCE,
        supported_healthcare_domains=["revenue_cycle_management", "payer_claims_review"],
        documentation="docs/platform/PHASE4-COMPOSITION-ENGINE.md (Multi-Agent Collaboration)",
        input_model=RevenueSpecialistOpinionInput,
        output_model=SpecialistOpinionOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = RevenueSpecialistOpinionInput.model_validate(request.payload)
        started = time.monotonic()
        user_content = json.dumps(
            {"claim_id": parsed.claim_id, "revenue_assessment": parsed.revenue_assessment}
        )
        opinion = await _call_specialist(
            system_prompt=_REVENUE_SYSTEM_PROMPT, user_content=user_content, specialist="revenue"
        )
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=SpecialistOpinionOutput(opinion=opinion).model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail="No upstream beyond the model router.")


# ---------------------------------------------------------------------------
# collaboration.synthesize_opinions
# ---------------------------------------------------------------------------

_SYNTHESIS_SYSTEM_PROMPT = """You are reconciling two independent specialist opinions on the same \
case: a clinical documentation specialist's opinion and a revenue integrity specialist's opinion. \
They reasoned independently and did not see each other's findings.

Produce ONE combined verdict. Explicitly separate where the two specialists AGREE, where one \
raises something the other did not consider (complementary, not necessarily a conflict), and \
where they genuinely DISAGREE (e.g. one is unconcerned while the other is not). Never silently \
average away a disagreement — name it.

Respond with ONLY a JSON object, no prose, matching this shape:
{"overall_concern_level": "low"|"medium"|"high", "combined_summary": "<2-3 sentences>", \
"agreements": ["<point both raised>", ...], "disagreements": ["<point where they differ>", ...], \
"recommendation": "<one concrete next action>"}"""


class SynthesizeOpinionsInput(BaseModel):
    clinical_opinion: dict[str, Any] = Field(
        description="A collaboration.clinical_specialist_opinion output's .opinion field, verbatim."
    )
    revenue_opinion: dict[str, Any] = Field(
        description="A collaboration.revenue_specialist_opinion output's .opinion field, verbatim."
    )


class SynthesizedReview(BaseModel):
    overall_concern_level: Literal["low", "medium", "high"]
    combined_summary: str
    agreements: list[str] = Field(default_factory=list)
    disagreements: list[str] = Field(default_factory=list)
    recommendation: str


class SynthesizeOpinionsOutput(BaseModel):
    synthesis: SynthesizedReview


class SynthesizeOpinionsCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="collaboration.synthesize_opinions",
        version="0.1.0",
        title="Reconcile two independent specialist opinions into one recommendation",
        description=(
            "LLM-based arbitration over two specialists' independent findings — explicitly names "
            "agreement and disagreement rather than averaging them away. Distinct from "
            "executive.prioritize_claims_risk's deterministic (non-LLM) merge of capability "
            "outputs: this reconciles two independent LLM JUDGMENTS, not two raw signals."
        ),
        category="collaboration",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            required_roles=["org_admin", "org_viewer"], mutating=False, requires_approval=False
        ),
        tags=["multi-agent", "arbitration", "synthesis"],
        owner="hiva-composition-engine",
        domain=CapabilityDomain.COLLABORATIVE_INTELLIGENCE,
        supported_healthcare_domains=["clinical_documentation_improvement", "revenue_cycle_management"],
        documentation="docs/platform/PHASE4-COMPOSITION-ENGINE.md (Multi-Agent Collaboration)",
        input_model=SynthesizeOpinionsInput,
        output_model=SynthesizeOpinionsOutput,
    )

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = SynthesizeOpinionsInput.model_validate(request.payload)
        started = time.monotonic()
        from app.providers.model_router import get_model_router

        messages = [
            {"role": "system", "content": _SYNTHESIS_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "clinical_opinion": parsed.clinical_opinion,
                        "revenue_opinion": parsed.revenue_opinion,
                    }
                ),
            },
        ]
        try:
            router = get_model_router()
            response = await router.chat_with_usage(messages, task=TaskType.REASONING, temperature=0.0)
            synthesis = SynthesizedReview.model_validate(json.loads(response.content))
        except Exception as exc:  # noqa: BLE001 — same posture as _call_specialist
            raise CapabilityExecutionFailed(f"synthesis failed: {exc!r}") from exc

        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=SynthesizeOpinionsOutput(synthesis=synthesis).model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail="No upstream beyond the model router.")


def build_capabilities() -> list[
    ClinicalSpecialistOpinionCapability | RevenueSpecialistOpinionCapability | SynthesizeOpinionsCapability
]:
    return [
        ClinicalSpecialistOpinionCapability(),
        RevenueSpecialistOpinionCapability(),
        SynthesizeOpinionsCapability(),
    ]
