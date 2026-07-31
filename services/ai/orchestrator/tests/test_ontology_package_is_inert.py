"""
hiva-ontology (Phase 3 proposal increment, docs/platform/PHASE3-DATA-FABRIC.md) ships zero
content and zero capabilities on purpose — the one real, stable provider identifier in this
codebase (chatbot_platform's claims `provider_id`) is never returned by any HTTP route, only used
internally for risk-score lookups, and exposing it would mean editing the vetting layer's
pre-existing in-flight files (see `hiva_ontology.resolver`'s module docstring). This test is the
permanent proof of the "zero content" half of that claim: installing the package must not add
anything to the capability catalogue. If this test ever fails, it means something in
hiva-ontology started registering a capability without a real backend behind it, and
PHASE3-DATA-FABRIC.md's disposition needs to be re-examined before that capability ships.
"""

from app.fabric.registry import build_capability_registry


def test_installing_hiva_ontology_adds_nothing_to_the_catalogue():
    import hiva_ontology  # noqa: F401 - the import succeeding proves it's installed

    registry = build_capability_registry()
    ontology_names = [n for n in registry.names() if n.startswith("ontology.")]
    assert ontology_names == []


def test_provider_resolver_default_is_the_null_implementation():
    from hiva_ontology.resolver import NullProviderResolver, resolve_provider_resolver

    assert isinstance(resolve_provider_resolver(), NullProviderResolver)
