"""
TerminologyProvider — the swappable backend for clinical code-system lookups (ICD-10-CM/PCS,
SNOMED CT, LOINC, RxNorm, UMLS). No terminology data ships in this package: ICD-10-CM/PCS and
LOINC are freely distributable and a future increment could bundle a real loader for them, but
SNOMED CT and UMLS require a license this platform does not hold and must never bundle silently
— see PHASE2.md §5. `NullTerminologyProvider` is the only implementation here, and it is honest
about doing nothing.

Discovered via the `hiva.cdi.terminology` entry-point group, mirroring `hiva.claims.rulepacks`'
discipline exactly: a provider declares which code systems it serves and their versions; nothing
above this layer guesses.
"""

from typing import Protocol, runtime_checkable

from pydantic import BaseModel


class CodeInfo(BaseModel):
    system: str
    code: str
    display: str
    version: str


@runtime_checkable
class TerminologyProvider(Protocol):
    provider_id: str
    system_versions: dict[str, str]
    """Code system -> version this provider currently serves, e.g. {"icd10cm": "2026"}."""

    async def lookup_code(self, system: str, code: str) -> CodeInfo | None: ...

    async def search(self, system: str, term: str, *, limit: int = 20) -> list[CodeInfo]: ...

    async def validate_code(self, system: str, code: str) -> bool: ...


class NullTerminologyProvider:
    """The only implementation shipped here. Answers every call honestly: nothing is known,
    because no terminology data is loaded. A capability built on top of this (none exist yet —
    see registry.py's discovery logic) would see empty results and an empty `system_versions`,
    never a fabricated code."""

    provider_id = "null"
    system_versions: dict[str, str] = {}

    async def lookup_code(self, system: str, code: str) -> CodeInfo | None:
        return None

    async def search(self, system: str, term: str, *, limit: int = 20) -> list[CodeInfo]:
        return []

    async def validate_code(self, system: str, code: str) -> bool:
        return False
