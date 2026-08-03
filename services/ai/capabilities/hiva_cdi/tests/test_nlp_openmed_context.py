"""OpenMedContextNlpEngine — real NER + real ConText inference (not mocked), the exact three
assertion cases that matter for this engine's whole reason to exist: negation, historical
temporality, and family attribution. `hiva_cdi[nlp]` is optional (torch/transformers/spacy are
heavy) — these tests skip cleanly wherever that extra isn't installed, rather than failing the
whole suite, and are the real thing wherever it is (this session's venv with openmed+medspacy
installed proved every one of these cases live before this file was written)."""

import pytest

pytest.importorskip("openmed")
pytest.importorskip("medspacy")

from hiva_cdi.nlp import ClinicalNlpEngine
from hiva_cdi.nlp_openmed_context import OpenMedContextNlpEngine


@pytest.fixture(scope="module")
def engine() -> OpenMedContextNlpEngine:
    return OpenMedContextNlpEngine()


def test_satisfies_the_protocol(engine):
    assert isinstance(engine, ClinicalNlpEngine)
    assert engine.engine_id == "openmed_context"
    assert engine.model_version


async def test_negation_is_detected(engine):
    concepts = await engine.extract_concepts("Patient has no chest pain.")
    assert concepts
    assert all(c.negated for c in concepts)
    assert all(c.concept_id is None for c in concepts)


async def test_historical_temporality_is_detected(engine):
    concepts = await engine.extract_concepts("Patient has a history of diabetes.")
    assert concepts
    assert any(c.temporality == "historical" for c in concepts)
    assert all(not c.negated for c in concepts)


async def test_family_attribution_is_detected(engine):
    concepts = await engine.extract_concepts("Family history of breast cancer.")
    assert concepts
    assert any(c.attribution == "family_member" for c in concepts)


async def test_clean_affirmed_current_patient_baseline(engine):
    concepts = await engine.extract_concepts("Patient started on imatinib for chronic myeloid leukemia.")
    assert len(concepts) >= 2  # the drug and the disease, from the two paired models
    for c in concepts:
        assert c.negated is False
        assert c.temporality == "current"
        assert c.attribution == "patient"
        assert c.concept_id is None
        assert 0.0 <= c.confidence <= 1.0


async def test_no_entities_in_unrelated_text(engine):
    concepts = await engine.extract_concepts("The weather today is sunny and mild.")
    assert concepts == []
