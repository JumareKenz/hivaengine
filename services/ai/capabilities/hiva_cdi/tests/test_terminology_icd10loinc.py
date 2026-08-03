"""Icd10LoincTerminologyProvider — real lookups against the actual bundled ICD-10-CM/PCS/LOINC
data (not fixtures/mocks), same "verify against the real thing" discipline test_protocols.py's
Null* tests already establish for the honest-emptiness case."""

import pytest

from hiva_cdi.terminology import TerminologyProvider
from hiva_cdi.terminology_icd10loinc import Icd10LoincTerminologyProvider


@pytest.fixture(scope="module")
def provider() -> Icd10LoincTerminologyProvider:
    return Icd10LoincTerminologyProvider()


def test_satisfies_the_protocol(provider):
    assert isinstance(provider, TerminologyProvider)
    assert provider.provider_id == "icd10loinc"


def test_system_versions_reflect_what_actually_loaded(provider):
    assert provider.system_versions == {"icd10cm": "2026", "icd10pcs": "2026", "loinc": "2.82"}


async def test_real_icd10cm_lookup(provider):
    info = await provider.lookup_code("icd10cm", "A000")
    assert info is not None
    assert info.system == "icd10cm"
    assert info.version == "2026"
    assert "cholerae" in info.display.lower()


async def test_real_icd10pcs_lookup(provider):
    info = await provider.lookup_code("icd10pcs", "0016070")
    assert info is not None
    assert info.system == "icd10pcs"
    assert "bypass" in info.display.lower()


async def test_real_loinc_lookup(provider):
    info = await provider.lookup_code("loinc", "100000-9")
    assert info is not None
    assert info.system == "loinc"
    assert info.version == "2.82"
    assert "loinc" in info.display.lower()


async def test_unknown_code_returns_none_not_fabricated(provider):
    assert await provider.lookup_code("icd10cm", "ZZZ999") is None
    assert await provider.lookup_code("loinc", "not-a-real-code") is None


async def test_unknown_system_returns_none(provider):
    """A system this provider never loaded (e.g. SNOMED CT) must answer honestly, same as an
    unknown code — never a KeyError, never a guess."""
    assert await provider.lookup_code("snomedct", "12345") is None
    assert await provider.search("snomedct", "anything") == []
    assert await provider.validate_code("snomedct", "12345") is False


async def test_validate_code_true_and_false(provider):
    assert await provider.validate_code("icd10cm", "A000") is True
    assert await provider.validate_code("icd10cm", "NOTREAL") is False


async def test_search_is_scoped_to_the_requested_system_and_bounded(provider):
    results = await provider.search("icd10cm", "cholera", limit=3)
    assert 0 < len(results) <= 3
    assert all(r.system == "icd10cm" for r in results)
    assert all("cholera" in r.display.lower() for r in results)


async def test_search_across_different_systems_does_not_cross_contaminate(provider):
    icd10cm_results = await provider.search("icd10cm", "bypass", limit=20)
    icd10pcs_results = await provider.search("icd10pcs", "bypass", limit=20)
    assert all(r.system == "icd10cm" for r in icd10cm_results)
    assert all(r.system == "icd10pcs" for r in icd10pcs_results)
    # Both systems genuinely contain "bypass" findings (real overlap, not a fabricated example) —
    # PCS has many more (bypass is a whole root operation), CM has fewer (e.g. gastric bypass Z-codes).
    assert len(icd10pcs_results) > 0
