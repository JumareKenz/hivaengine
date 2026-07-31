"""
Ontology entity types for cross-system identity. `ResolvedProvider` is the only one that ships
today — see docs/platform/PHASE3-DATA-FABRIC.md §1 for why Patient/Facility entities don't ship
yet: nothing in this codebase has a stable, non-free-text patient identifier, and no two
connected sources share an overlapping facility identity to resolve between.
"""

from pydantic import BaseModel, Field


class ResolvedProvider(BaseModel):
    ontology_id: str = Field(
        description="Cross-system identity for this provider. Until a second source's provider "
        "identity is ever resolved against this one, a real ProviderResolver implementation can "
        "only honestly set this to an identity function of (source, source_provider_id) — true "
        "cross-source resolution has nothing to resolve against yet "
        "(docs/platform/PHASE3-DATA-FABRIC.md §1)."
    )
    source: str = Field(
        description='Which connected system this identity came from, e.g. "hip_mysql_claims".'
    )
    source_provider_id: str
    display_name: str | None = None
    npi: str | None = Field(
        default=None,
        description="National Provider Identifier — the real, stable, cross-system key this "
        "entity would ideally be modeled around, if a connected source ever captures one. Not "
        "present in any source connected to this platform today.",
    )
