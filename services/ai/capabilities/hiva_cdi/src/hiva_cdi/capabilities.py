"""
The `cdi.*` capability family — the first real capabilities this package registers, now that
`Icd10LoincTerminologyProvider` (terminology_icd10loinc.py) and `OpenMedContextNlpEngine`
(nlp_openmed_context.py) exist. Both capabilities wrap an already-constructed provider/engine —
real data/model loading happens once at construction (`registry.py`'s job), not per call. No I/O
of its own beyond that, matching `hiva_claims_intelligence`'s/`hiva_revenue_integrity`'s "the
capability wraps a real port" convention, just with a locally-constructed provider instead of a
host-injected upstream client — the same posture `app/fabric/executive.py`'s
`PrioritizeClaimsRiskCapability` already established for a no-upstream capability.
"""

import logging
import time
from typing import ClassVar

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

from hiva_cdi.nlp import ClinicalConcept, ClinicalNlpEngine
from hiva_cdi.terminology import CodeInfo, TerminologyProvider
from hiva_cdi.terminology_icd10loinc import Icd10LoincTerminologyProvider

logger = logging.getLogger("hiva.cdi.capabilities")

OWNER = "hiva-cdi"
DOCUMENTATION = "docs/platform/PHASE2.md §5 (Phase 2B — Clinical Documentation Intelligence)"


def _permissions(timeout_seconds: float) -> CapabilityPermissions:
    return CapabilityPermissions(
        required_roles=["org_admin", "org_viewer"], mutating=False, requires_approval=False,
        timeout_seconds=timeout_seconds,
    )


class TerminologyLookupInput(BaseModel):
    system: str = Field(min_length=1, description="e.g. 'icd10cm', 'icd10pcs', 'loinc'.")
    code: str = Field(min_length=1)


class TerminologyLookupOutput(BaseModel):
    result: CodeInfo | None = None
    """Null when the system isn't loaded or the code isn't found — never a fabricated
    description, matching TerminologyProvider's own honesty contract."""


class TerminologyLookupCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="cdi.terminology_lookup",
        version="0.1.0",
        title="Look up a clinical code",
        description=(
            "Look up a code's display name in a connected terminology system (ICD-10-CM, "
            "ICD-10-PCS, LOINC). Returns null if the system isn't loaded or the code isn't "
            "found, never a fabricated description."
        ),
        category="clinical",
        stability=Stability.EXPERIMENTAL,
        permissions=_permissions(timeout_seconds=5.0),
        tags=["clinical", "terminology", "icd10", "loinc"],
        owner=OWNER,
        domain=CapabilityDomain.CLINICAL_INTELLIGENCE,
        supported_healthcare_domains=["clinical_documentation_improvement", "coding"],
        documentation=DOCUMENTATION,
        input_model=TerminologyLookupInput,
        output_model=TerminologyLookupOutput,
    )

    def __init__(self, provider: TerminologyProvider) -> None:
        self._provider = provider

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = TerminologyLookupInput.model_validate(request.payload)
        started = time.monotonic()
        info = await self._provider.lookup_code(parsed.system, parsed.code)
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=TerminologyLookupOutput(result=info).model_dump(mode="json"),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        loaded = ", ".join(sorted(self._provider.system_versions)) or "none"
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail=f"Terminology systems loaded: {loaded}")


class TerminologySearchInput(BaseModel):
    system: str = Field(min_length=1, description="e.g. 'icd10cm', 'icd10pcs', 'loinc'.")
    term: str = Field(min_length=1)
    limit: int = Field(default=20, ge=1, le=50)


class TerminologySearchOutput(BaseModel):
    results: list[CodeInfo] = Field(default_factory=list)
    count: int = 0


class TerminologySearchCapability:
    """Wraps `TerminologyProvider.search()` — already real, already tested
    (test_terminology_icd10loinc.py), just never exposed as its own capability until now.

    Deliberately NOT a coding assignment: this is free-text substring matching against a
    terminology system's display names, a weaker signal than real entity linking (which this
    platform explicitly chose not to build — cdi.extract_concepts's concept_id is always null).
    Every result is a CANDIDATE for a human to review, not a confirmed code — the descriptor and
    every caller-facing label must keep saying so.
    """

    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="cdi.terminology_search",
        version="0.1.0",
        title="Search for candidate clinical codes by text",
        description=(
            "Free-text search for candidate codes in a connected terminology system (ICD-10-CM, "
            "ICD-10-PCS, LOINC), matched by substring against each code's display name. Returns "
            "CANDIDATE matches for a human to review — this is not entity linking or a confirmed "
            "coding assignment; a term may match zero, one, or many codes."
        ),
        category="clinical",
        stability=Stability.EXPERIMENTAL,
        permissions=_permissions(timeout_seconds=5.0),
        tags=["clinical", "terminology", "icd10", "loinc", "search"],
        owner=OWNER,
        domain=CapabilityDomain.CLINICAL_INTELLIGENCE,
        supported_healthcare_domains=["clinical_documentation_improvement", "coding"],
        documentation=DOCUMENTATION,
        input_model=TerminologySearchInput,
        output_model=TerminologySearchOutput,
    )

    def __init__(self, provider: TerminologyProvider) -> None:
        self._provider = provider

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = TerminologySearchInput.model_validate(request.payload)
        started = time.monotonic()
        results = await self._provider.search(parsed.system, parsed.term, limit=parsed.limit)
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=TerminologySearchOutput(results=results, count=len(results)).model_dump(mode="json"),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        loaded = ", ".join(sorted(self._provider.system_versions)) or "none"
        return CapabilityHealth(status=HealthStatus.HEALTHY, detail=f"Terminology systems loaded: {loaded}")


class ExtractConceptsInput(BaseModel):
    text: str = Field(min_length=1)


class ExtractConceptsOutput(BaseModel):
    concepts: list[ClinicalConcept] = Field(default_factory=list)
    count: int = 0


class ExtractConceptsCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="cdi.extract_concepts",
        version="0.1.0",
        title="Extract clinical concepts from text",
        description=(
            "Extract clinical entities (diseases, drugs) from free text, each carrying "
            "negation/temporality/attribution status determined by the ConText algorithm. Does "
            "NOT code extracted entities to a terminology system (concept_id is always null) — "
            "use cdi.terminology_lookup separately to resolve a known code."
        ),
        category="clinical",
        stability=Stability.EXPERIMENTAL,
        permissions=_permissions(timeout_seconds=30.0),
        tags=["clinical", "nlp", "concept-extraction", "negation-detection"],
        owner=OWNER,
        domain=CapabilityDomain.CLINICAL_INTELLIGENCE,
        supported_healthcare_domains=["clinical_documentation_improvement"],
        documentation=DOCUMENTATION,
        input_model=ExtractConceptsInput,
        output_model=ExtractConceptsOutput,
    )

    def __init__(self, engine: ClinicalNlpEngine) -> None:
        self._engine = engine

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = ExtractConceptsInput.model_validate(request.payload)
        started = time.monotonic()
        concepts = await self._engine.extract_concepts(parsed.text)
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=ExtractConceptsOutput(concepts=concepts, count=len(concepts)).model_dump(mode="json"),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(
            status=HealthStatus.HEALTHY,
            detail=f"NLP engine: {self._engine.engine_id}@{self._engine.model_version}",
        )


def build_capabilities() -> list[TerminologyLookupCapability | TerminologySearchCapability | ExtractConceptsCapability]:
    """What a host registers (mirrors `hiva_claims_intelligence.build_capabilities`'s role) —
    unlike that family, this one needs no host-injected port: both providers are pure local
    computation once their own data/models are loaded, so this package constructs them itself.

    `cdi.extract_concepts` needs `hiva_cdi[nlp]` (openmed/medspacy/spacy) installed;
    `cdi.terminology_lookup` does not. If the `nlp` extra is missing, terminology still
    registers — the two are genuinely separable failure domains, and a missing optional ML
    dependency must never take down the terminology lookup with it.

    Construction, not just import, is wrapped: `OpenMedContextNlpEngine()` itself imports
    `medspacy` internally (nlp_openmed_context.py's own deferred-import docstring explains why,
    including a live-verified deployment note), so an import that succeeds can still fail at
    construction — most notably, nltk's own CWE-427 import-security hook blocking `regex` when
    a venv is nested under the project root (this codebase's own layout) and
    `NLTK_DISABLE_IMPORT_SECURITY=1` isn't set in the launch environment. That must degrade the
    same way a missing dependency does, not crash the whole capability registry.
    """
    terminology_provider = Icd10LoincTerminologyProvider()
    capabilities: list[TerminologyLookupCapability | TerminologySearchCapability | ExtractConceptsCapability] = [
        TerminologyLookupCapability(terminology_provider),
        TerminologySearchCapability(terminology_provider),
    ]
    try:
        from hiva_cdi.nlp_openmed_context import OpenMedContextNlpEngine

        engine = OpenMedContextNlpEngine()
    except ImportError as exc:
        logger.warning("cdi.extract_concepts unavailable (%s); skipping.", exc)
    else:
        capabilities.append(ExtractConceptsCapability(engine))
    return capabilities
