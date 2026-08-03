"""The cdi.* family's registration mechanics — `register_clinical_intelligence` in
app/fabric/registry.py. Real inference for both providers/engines is covered directly in
hiva_cdi's own test suite (test_terminology_icd10loinc.py, test_nlp_openmed_context.py); this
file covers descriptor shape and the registration decision logic itself, including the real
nltk/regex construction-failure path found while verifying this increment live — cheaply, with a
fake NLP engine, rather than paying for real model loading twice."""

import pytest

from app.fabric.registry import build_capability_registry
from shared.fabric.contracts import CapabilityContext, CapabilityDomain, CapabilityRequest, Stability


def _ctx(roles: list[str] | None = None) -> CapabilityContext:
    return CapabilityContext(
        tenant_id="tenant-1", user_id="user-1", roles=roles or ["org_admin"], correlation_id="corr-1"
    )


def test_terminology_lookup_is_always_registered():
    """cdi.terminology_lookup has no optional dependency — must register in every environment
    this suite runs in, unlike cdi.extract_concepts (see nlp_openmed_context.py's own deployment
    note on why that one is environment-sensitive in this codebase's nested-venv layout)."""
    registry = build_capability_registry()
    descriptor = registry.describe("cdi.terminology_lookup")
    assert descriptor.category == "clinical"
    assert descriptor.domain == CapabilityDomain.CLINICAL_INTELLIGENCE
    assert descriptor.stability == Stability.EXPERIMENTAL
    assert set(descriptor.permissions.required_roles) == {"org_admin", "org_viewer"}
    assert descriptor.permissions.mutating is False


def test_terminology_search_is_always_registered_and_returns_real_candidates():
    """cdi.terminology_search wraps TerminologyProvider.search() — same no-optional-dependency
    posture as cdi.terminology_lookup. Exercised against the real bundled ICD-10-CM data, not a
    fixture — the point of this capability is genuinely searchable real data."""
    registry = build_capability_registry()
    descriptor = registry.describe("cdi.terminology_search")
    assert descriptor.category == "clinical"
    assert descriptor.domain == CapabilityDomain.CLINICAL_INTELLIGENCE
    assert "candidate" in descriptor.description.lower()  # must never imply a confirmed coding

    capability = registry.resolve("cdi.terminology_search")
    import asyncio

    result = asyncio.run(
        capability.execute(
            CapabilityRequest(payload={"system": "icd10cm", "term": "chest pain", "limit": 5}), _ctx()
        )
    )
    assert result.success is True
    assert result.output["count"] > 0
    assert all("chest pain" in r["display"].lower() for r in result.output["results"])


def test_build_capabilities_registers_both_when_the_nlp_engine_constructs_cleanly(monkeypatch):
    """Exercises the real try/except structure in hiva_cdi.capabilities.build_capabilities()
    without paying for real OpenMed/medspacy model loading — a lightweight fake standing in for
    OpenMedContextNlpEngine, patched at the module attribute the deferred import reads from."""
    import hiva_cdi.nlp_openmed_context as nlp_module
    from hiva_cdi import build_capabilities

    class _FakeEngine:
        engine_id = "fake"
        model_version = "0.0.0"

        async def extract_concepts(self, text):
            return []

    monkeypatch.setattr(nlp_module, "OpenMedContextNlpEngine", _FakeEngine)

    capabilities = build_capabilities()
    names = {c.descriptor.name for c in capabilities}
    assert names == {"cdi.terminology_lookup", "cdi.terminology_search", "cdi.extract_concepts"}


def test_build_capabilities_degrades_to_terminology_only_when_nlp_engine_fails_to_construct(monkeypatch):
    """The real failure mode found live in this environment (nltk's CWE-427 hook blocking `regex`
    when the venv is nested under the project root and NLTK_DISABLE_IMPORT_SECURITY isn't set) —
    simulated here via a fake that raises the same exception type, so this stays a fast unit test
    rather than depending on this specific environment's directory layout."""
    import hiva_cdi.nlp_openmed_context as nlp_module
    from hiva_cdi import build_capabilities

    def _raise(*args, **kwargs):
        raise ImportError("Blocked import of regex from current working directory for security reasons.")

    monkeypatch.setattr(nlp_module, "OpenMedContextNlpEngine", _raise)

    capabilities = build_capabilities()
    names = {c.descriptor.name for c in capabilities}
    assert names == {"cdi.terminology_lookup", "cdi.terminology_search"}
