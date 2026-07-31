"""
hiva-cdi (Phase 2B, docs/platform/PHASE2.md §5) ships zero content and zero capabilities on
purpose — it is a protocol layer for terminology/NLP/rules/DRG-grouping backends that do not
exist yet in this codebase. This test is the permanent proof of that claim: installing the
package must not add anything to the catalogue. If this test ever fails, it means something in
hiva-cdi started registering a capability, and PHASE2.md §5's "no fake implementations" claim
needs to be re-examined before that capability ships.
"""

from app.fabric.registry import build_capability_registry


def test_installing_hiva_cdi_adds_nothing_to_the_catalogue():
    import hiva_cdi  # noqa: F401 - the import succeeding proves it's installed

    registry = build_capability_registry()
    cdi_names = [n for n in registry.names() if n.startswith("cdi.") or n.startswith("terminology.")]
    assert cdi_names == []


def test_every_protocol_default_is_the_null_implementation():
    from hiva_cdi.grouper import NullGrouperService, resolve_grouper
    from hiva_cdi.nlp import NullClinicalNlpEngine
    from hiva_cdi.rules import installed_rulepacks
    from hiva_cdi.terminology import NullTerminologyProvider

    assert isinstance(resolve_grouper(), NullGrouperService)
    assert installed_rulepacks() == []
    # NullClinicalNlpEngine/NullTerminologyProvider have no discovery mechanism (no capability
    # consumes them yet), so their "default" is simply the only implementation that exists.
    assert NullClinicalNlpEngine().model_version == "none"
    assert NullTerminologyProvider().system_versions == {}
