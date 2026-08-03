"""HIVA Clinical Documentation Intelligence (cdi.*). See docs/platform/PHASE2.md §5.

Two of the four Phase 2B protocols now have real, registered implementations:
`Icd10LoincTerminologyProvider` (real ICD-10-CM/PCS/LOINC lookup) and `OpenMedContextNlpEngine`
(real OpenMed NER + medspacy ConText negation/temporality/attribution). `ClinicalRulePack` and
`GrouperService` remain protocol-only, shipping only a `Null*`/no-op default — real rule content
and a real DRG grouper integration are still genuinely blocked (licensing/content, not
engineering) — see rules.py/grouper.py. Hosts register via `build_capabilities()`."""

from hiva_cdi.capabilities import build_capabilities

__version__ = "0.2.0"

__all__ = ["build_capabilities", "__version__"]
