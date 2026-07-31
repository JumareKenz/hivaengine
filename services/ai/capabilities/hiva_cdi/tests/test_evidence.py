from hiva_cdi.evidence import Evidence, SourceSpan


def test_complete_evidence_needs_provenance_and_grounding():
    complete = Evidence(
        source_spans=[SourceSpan(start=0, end=5, text="fever")],
        confidence=0.9,
        rule_id="CC-001",
        terminology_version={"icd10cm": "2026"},
    )
    assert complete.is_complete()


def test_missing_provenance_is_incomplete():
    no_provenance = Evidence(
        source_spans=[SourceSpan(start=0, end=5, text="fever")],
        confidence=0.9,
        terminology_version={"icd10cm": "2026"},
    )
    assert not no_provenance.is_complete()


def test_missing_grounding_is_incomplete():
    no_grounding = Evidence(confidence=0.9, rule_id="CC-001")
    assert not no_grounding.is_complete()


def test_model_version_alone_counts_as_provenance():
    e = Evidence(
        source_spans=[SourceSpan(start=0, end=5, text="fever")],
        confidence=0.5,
        model_version="clinical-nlp-v1",
    )
    assert e.is_complete()


def test_confidence_bounds_enforced():
    import pydantic
    import pytest

    with pytest.raises(pydantic.ValidationError):
        Evidence(confidence=1.5)
    with pytest.raises(pydantic.ValidationError):
        Evidence(confidence=-0.1)
