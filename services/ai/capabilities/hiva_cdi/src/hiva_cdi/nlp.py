"""
ClinicalNlpEngine — the swappable backend for concept extraction over clinical text (concept
identification, negation, temporality, attribution, clinical specificity). No NLP model or
library ships in this package — see PHASE2.md §5 for why nothing here is faked.

`NullClinicalNlpEngine` is the only implementation: it extracts nothing and says so, rather than
approximating extraction with string matching that would look like real NLP and isn't.
"""

from typing import Protocol, runtime_checkable

from pydantic import BaseModel

from hiva_cdi.evidence import SourceSpan


class ClinicalConcept(BaseModel):
    text: str
    span: SourceSpan
    concept_id: str | None = None
    """Terminology-coded identifier for this concept, when the extractor also codes what it
    finds. None for engines that extract spans without coding them."""
    negated: bool = False
    temporality: str = "current"  # current | historical | hypothetical | family
    attribution: str = "patient"  # patient | family_member | other
    confidence: float = 0.0


@runtime_checkable
class ClinicalNlpEngine(Protocol):
    engine_id: str
    model_version: str

    async def extract_concepts(self, text: str) -> list[ClinicalConcept]: ...


class NullClinicalNlpEngine:
    engine_id = "null"
    model_version = "none"

    async def extract_concepts(self, text: str) -> list[ClinicalConcept]:
        return []
