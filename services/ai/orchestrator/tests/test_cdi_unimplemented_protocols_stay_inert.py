"""
Replaces test_cdi_package_is_inert.py, whose blanket claim ("hiva-cdi ships zero capabilities on
purpose") is no longer true — the Clinical Documentation Intelligence increment gave
`TerminologyProvider` and `ClinicalNlpEngine` real, bundled-data/OpenMed+medspacy-backed
implementations, registered as `cdi.terminology_lookup`/`cdi.extract_concepts` (see
app/fabric/registry.py's `register_clinical_intelligence`, tests/test_clinical_capabilities.py).
That old test's own docstring anticipated exactly this: "if this test ever fails... PHASE2.md
§5's 'no fake implementations' claim needs to be re-examined before that capability ships" — this
increment IS that re-examination, done honestly (real public-domain ICD-10-CM/PCS data, the
user's own real licensed LOINC download, real OpenMed NER + real medspacy ConText inference, all
live-verified — not a fake implementation shipping under the old guardrail's nose).

What's still genuinely true and still worth a permanent guardrail: `ClinicalRulePack` and
`GrouperService` remain unimplemented (real rule content and a real CMS grouper integration are
separate, larger, still-unstarted efforts — see rules.py/grouper.py's own module docstrings) —
installing hiva-cdi must still add nothing capability-shaped for those two.
"""

from app.fabric.registry import build_capability_registry


def test_rules_and_grouper_protocols_still_register_no_capability():
    """The narrowed version of the old blanket claim: hiva-cdi's two still-unimplemented
    protocols (rules, grouper) must never appear in the catalogue, even though terminology/nlp
    now legitimately do."""
    registry = build_capability_registry()
    names = registry.names()
    assert not any("rule" in n or "grouper" in n or "drg" in n for n in names if n.startswith("cdi."))


def test_rules_and_grouper_defaults_are_still_honestly_empty():
    from hiva_cdi.grouper import NullGrouperService, resolve_grouper
    from hiva_cdi.rules import installed_rulepacks

    assert isinstance(resolve_grouper(), NullGrouperService)
    assert installed_rulepacks() == []


def test_null_terminology_and_nlp_defaults_are_still_honest_fallbacks():
    """NullTerminologyProvider/NullClinicalNlpEngine are no longer "the only implementation that
    exists" (Icd10LoincTerminologyProvider/OpenMedContextNlpEngine are real, registered
    alternatives now) — but they still exist as honest, structurally-valid fallbacks a caller
    without those real backends configured could still use, and must still answer emptily rather
    than fabricate anything."""
    from hiva_cdi.nlp import NullClinicalNlpEngine
    from hiva_cdi.terminology import NullTerminologyProvider

    assert NullClinicalNlpEngine().model_version == "none"
    assert NullTerminologyProvider().system_versions == {}
