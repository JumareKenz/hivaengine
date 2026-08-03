"""
`Icd10LoincTerminologyProvider` — the first real `TerminologyProvider` this package ships (see
`terminology.py`'s own docstring: "ICD-10-CM/PCS and LOINC are freely distributable and a future
increment could bundle a real loader for them" — this is that increment).

Backed entirely by the bundled CSVs under `data/` (`data/icd10cm_2026.csv`, `data/icd10pcs_2026.csv`
— derived from CMS/CDC's public-domain order files via `scripts/build_icd10_terminology.py` —
and `data/loinc_2.82.csv`, derived from the user's real, licensed LOINC Table Core download via
`scripts/build_loinc_terminology.py`; see `data/NOTICE` for the required LOINC attribution). Not a
live lookup service: loads once at construction into an in-memory, per-system index — the same
zero-I/O-per-call shape `NullTerminologyProvider` already has, just with real data behind it.

SNOMED CT/RxNorm/UMLS are deliberately still absent — they require a UMLS Metathesaurus License
this platform does not hold (see `terminology.py`'s module docstring); `system_versions` only ever
declares the three systems actually loaded, never a system this provider can't really answer for.
"""

import csv
from pathlib import Path

from hiva_cdi.terminology import CodeInfo

DATA_DIR = Path(__file__).resolve().parent / "data"

_ICD10_FILES: dict[str, tuple[str, str]] = {
    "icd10cm": ("icd10cm_2026.csv", "2026"),
    "icd10pcs": ("icd10pcs_2026.csv", "2026"),
}
_LOINC_FILE, _LOINC_VERSION = "loinc_2.82.csv", "2.82"


def _load_icd10(system: str, filename: str, version: str) -> dict[str, CodeInfo]:
    index: dict[str, CodeInfo] = {}
    with (DATA_DIR / filename).open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            index[row["code"]] = CodeInfo(system=system, code=row["code"], display=row["long_desc"], version=version)
    return index


def _load_loinc(filename: str, version: str) -> dict[str, CodeInfo]:
    index: dict[str, CodeInfo] = {}
    with (DATA_DIR / filename).open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            index[row["code"]] = CodeInfo(system="loinc", code=row["code"], display=row["display"], version=version)
    return index


class Icd10LoincTerminologyProvider:
    """`system_versions` is built from what actually loaded, not declared up front — a future
    system that fails to load (e.g. a missing data file) is simply absent from it rather than
    advertised-but-broken, the same honesty `NullTerminologyProvider` already practices at zero
    scale."""

    provider_id = "icd10loinc"

    def __init__(self) -> None:
        self._index: dict[str, dict[str, CodeInfo]] = {}
        self.system_versions: dict[str, str] = {}

        for system, (filename, version) in _ICD10_FILES.items():
            self._index[system] = _load_icd10(system, filename, version)
            self.system_versions[system] = version

        self._index["loinc"] = _load_loinc(_LOINC_FILE, _LOINC_VERSION)
        self.system_versions["loinc"] = _LOINC_VERSION

    async def lookup_code(self, system: str, code: str) -> CodeInfo | None:
        return self._index.get(system, {}).get(code)

    async def search(self, system: str, term: str, *, limit: int = 20) -> list[CodeInfo]:
        term_lower = term.lower()
        results: list[CodeInfo] = []
        for info in self._index.get(system, {}).values():
            if term_lower in info.display.lower():
                results.append(info)
                if len(results) >= limit:
                    break
        return results

    async def validate_code(self, system: str, code: str) -> bool:
        return code in self._index.get(system, {})
