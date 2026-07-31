"""Every Null* default satisfies its own protocol structurally, and answers honestly (empty /
unavailable / ungrouped) rather than fabricating clinical content — the whole point of this
package (PHASE2.md §5)."""

from hiva_cdi.grouper import GrouperService, NullGrouperService, resolve_grouper
from hiva_cdi.nlp import ClinicalNlpEngine, NullClinicalNlpEngine
from hiva_cdi.rules import ClinicalRulePack, enabled_features, installed_rulepacks
from hiva_cdi.terminology import NullTerminologyProvider, TerminologyProvider


async def test_null_terminology_provider_is_honest():
    provider = NullTerminologyProvider()
    assert isinstance(provider, TerminologyProvider)
    assert provider.system_versions == {}
    assert await provider.lookup_code("icd10cm", "A00") is None
    assert await provider.search("icd10cm", "cholera") == []
    assert await provider.validate_code("icd10cm", "A00") is False


async def test_null_nlp_engine_extracts_nothing():
    engine = NullClinicalNlpEngine()
    assert isinstance(engine, ClinicalNlpEngine)
    assert engine.model_version == "none"
    assert await engine.extract_concepts("patient reports fever and cough") == []


async def test_null_grouper_reports_ungrouped_not_a_fake_drg():
    grouper = NullGrouperService()
    assert isinstance(grouper, GrouperService)
    result = await grouper.group(diagnoses=["A00"], procedures=[], demographics={"age": 40})
    assert result.grouped is False
    assert result.drg_code is None
    assert result.cc_mcc_flags == []


def test_no_rulepacks_installed_by_default():
    """This package itself declares no hiva.cdi.rulepacks entry point — nothing should be
    discoverable in a clean test environment."""
    assert installed_rulepacks() == []
    assert enabled_features() == set()


def test_resolve_grouper_falls_back_to_null_when_none_installed():
    grouper = resolve_grouper()
    assert grouper.grouper_name == "null"


def test_rulepack_protocol_is_structurally_checkable():
    class FakePack:
        pack_id = "fake"
        version = "1.0.0"
        enables = ["cc_mcc_detection"]
        terminology = {"icd10cm": "2026"}

        def evaluate(self, clinical_context):
            return []

    assert isinstance(FakePack(), ClinicalRulePack)

    class NotAPack:
        pass

    assert not isinstance(NotAPack(), ClinicalRulePack)
