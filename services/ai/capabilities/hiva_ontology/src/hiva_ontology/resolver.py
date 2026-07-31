"""
ProviderResolver — the first Entity Resolution contract (docs/platform/PHASE3-DATA-FABRIC.md
§2/§4): given a source-scoped provider identifier, return the ontology's view of that provider,
or `None` if unresolvable.

Why this ships as a protocol only, with no real implementation, even though a real provider
identifier exists in this codebase: chatbot_platform's claims vetting engine fetches a real,
stable `provider_id` (`data_loader.py`'s `SQL_FETCH_CLAIM_HEADER`) and even loads real
provider-risk data with it (`stats_loader.py`'s `load_provider_risk`) — but neither value is ever
returned by any HTTP route. The vetting API response only carries claim_id/org_id/
vetting_status/checks/claim_summary/ai_recommendation/metadata
(`chatbot_platform/app/services/vetting/engine.py`'s `response` dict) — `provider_id` is used
internally, never surfaced. Exposing it would mean editing that route, and the entire vetting
layer carries pre-existing uncommitted in-flight modifications (the same constraint recorded in
PHASE2.md §1) — off-limits without the kind of explicit, narrowly-scoped exception the JWT
timezone fix was given. Until that exception is granted (or the in-flight work lands and the
route can be touched normally), there is no HTTP surface this package can honestly wrap, so it
ships the contract only — the identical disposition `hiva-cdi` chose for terminology/NLP/rules/
grouper in Phase 2B, and for the same reason: refusing to register beats registering a pretense.
"""

import logging
from importlib.metadata import entry_points
from typing import Protocol, runtime_checkable

from hiva_ontology.entities import ResolvedProvider

logger = logging.getLogger("hiva.ontology.resolver")

PROVIDER_RESOLVER_ENTRY_POINT_GROUP = "hiva.ontology.provider_resolvers"


@runtime_checkable
class ProviderResolver(Protocol):
    resolver_name: str

    async def resolve(self, *, source: str, source_provider_id: str) -> ResolvedProvider | None: ...


class NullProviderResolver:
    resolver_name = "null"

    async def resolve(self, *, source: str, source_provider_id: str) -> ResolvedProvider | None:
        return None


def resolve_provider_resolver(*, group: str = PROVIDER_RESOLVER_ENTRY_POINT_GROUP) -> ProviderResolver:
    """Same pattern as `hiva_cdi.grouper.resolve_grouper()`: at most one resolver per source is
    meaningfully active at a time, so this picks the first installed one and logs if more than
    one is found, rather than silently choosing arbitrarily."""
    found: list[ProviderResolver] = []
    for entry_point in entry_points(group=group):
        try:
            loaded = entry_point.load()
            resolver = loaded() if isinstance(loaded, type) else loaded
            if not isinstance(resolver, ProviderResolver):
                raise TypeError(f"{entry_point.value} does not satisfy the ProviderResolver protocol")
            found.append(resolver)
        except Exception:
            logger.exception(
                "Failed to load provider resolver from entry point %r; skipping.", entry_point.name
            )

    if not found:
        return NullProviderResolver()
    if len(found) > 1:
        logger.warning(
            "Multiple provider resolvers installed (%s); using %r. A tenant should have exactly "
            "one active resolver per source — installing more than one is a deployment "
            "configuration issue.",
            [r.resolver_name for r in found],
            found[0].resolver_name,
        )
    return found[0]
