"""NullProviderResolver satisfies its own protocol structurally, and answers honestly
(unresolvable) rather than fabricating a cross-system identity — the whole point of this
package (docs/platform/PHASE3-DATA-FABRIC.md)."""

from hiva_ontology.entities import ResolvedProvider
from hiva_ontology.resolver import NullProviderResolver, ProviderResolver, resolve_provider_resolver


async def test_null_resolver_is_honestly_unresolvable():
    resolver = NullProviderResolver()
    assert isinstance(resolver, ProviderResolver)
    result = await resolver.resolve(source="hip_mysql_claims", source_provider_id="123")
    assert result is None


def test_resolve_provider_resolver_falls_back_to_null_when_none_installed():
    resolver = resolve_provider_resolver()
    assert resolver.resolver_name == "null"


def test_provider_resolver_protocol_is_structurally_checkable():
    class FakeResolver:
        resolver_name = "fake"

        async def resolve(self, *, source: str, source_provider_id: str) -> ResolvedProvider | None:
            return ResolvedProvider(
                ontology_id=f"{source}:{source_provider_id}",
                source=source,
                source_provider_id=source_provider_id,
            )

    assert isinstance(FakeResolver(), ProviderResolver)

    class NotAResolver:
        pass

    assert not isinstance(NotAResolver(), ProviderResolver)


def test_resolved_provider_requires_its_identity_fields():
    import pydantic
    import pytest

    with pytest.raises(pydantic.ValidationError):
        ResolvedProvider()  # missing ontology_id/source/source_provider_id

    provider = ResolvedProvider(
        ontology_id="hip_mysql_claims:123", source="hip_mysql_claims", source_provider_id="123"
    )
    assert provider.display_name is None
    assert provider.npi is None
