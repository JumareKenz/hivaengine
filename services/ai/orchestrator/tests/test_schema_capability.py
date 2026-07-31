"""
SchemaCapability (Phase 2E, app/fabric/schema_capability.py): unit tests against a fake connector
(mirroring test_capability_adapters.py's style for ConnectorCapability) plus registration tests
against the real registry. Live cross-service schema fetch is covered by
scripts/e2e_verify_schema.py against real admin_chat/chatbot_platform.
"""

import pytest

from app.fabric.host import is_authorized
from app.fabric.registry import build_capability_registry
from app.fabric.schema_capability import SchemaCapability
from app.tools.connectors.base import ConnectorContext, SchemaDescriptor, SchemaEntity
from shared.fabric.contracts import (
    Capability,
    CapabilityContext,
    CapabilityRequest,
    CapabilityUnavailable,
)
from shared.fabric.registry import CapabilityRegistry

SCHEMA_FAMILY = {"data.schema", "data.schema_dhis2", "research.schema", "data.schema_rest_api"}


class FakeConnector:
    connector_type = "fake"

    def __init__(self, descriptor: SchemaDescriptor | None = None, error: Exception | None = None):
        self._descriptor = descriptor
        self._error = error
        self.calls: list[ConnectorContext] = []

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor:
        self.calls.append(ctx)
        if self._error:
            raise self._error
        return self._descriptor

    async def query(self, natural_language_query, ctx):  # pragma: no cover - unused by these tests
        raise NotImplementedError

    async def test_connection(self, ctx):  # pragma: no cover
        return True


@pytest.fixture
def ctx() -> CapabilityContext:
    return CapabilityContext(tenant_id="org-external-id", roles=["org_admin"])


async def test_maps_schema_descriptor_to_typed_output(ctx, monkeypatch):
    descriptor = SchemaDescriptor(
        connector_type="fake",
        entities=[
            SchemaEntity(
                name="claims",
                description="~1000 rows",
                fields=[{"name": "id", "type": "int", "description": "primary key"}],
            )
        ],
        raw={"db_type": "mysql"},
    )
    connector = FakeConnector(descriptor)
    cap = SchemaCapability(connector, name="test.schema", title="t", description="d")

    async def fake_resolve_tenant(_external_id):
        return "11111111-1111-1111-1111-111111111111"

    monkeypatch.setattr("app.fabric.adapters.resolve_internal_tenant_id", fake_resolve_tenant)

    result = await cap.execute(CapabilityRequest(payload={}), ctx)
    assert result.success
    assert result.output["entity_count"] == 1
    assert result.output["entities"][0]["name"] == "claims"
    assert result.output["entities"][0]["fields"][0]["name"] == "id"
    assert result.output["raw"] == {"db_type": "mysql"}
    assert result.output["source"] == "fake"


async def test_connector_failure_is_capability_unavailable(ctx, monkeypatch):
    connector = FakeConnector(error=RuntimeError("upstream down"))
    cap = SchemaCapability(connector, name="test.schema", title="t", description="d")

    async def fake_resolve_tenant(_external_id):
        return "11111111-1111-1111-1111-111111111111"

    monkeypatch.setattr("app.fabric.adapters.resolve_internal_tenant_id", fake_resolve_tenant)

    with pytest.raises(CapabilityUnavailable):
        await cap.execute(CapabilityRequest(payload={}), ctx)


async def test_unregistered_tenant_is_permission_denied(ctx, monkeypatch):
    connector = FakeConnector(SchemaDescriptor(connector_type="fake", entities=[]))
    cap = SchemaCapability(connector, name="test.schema", title="t", description="d")

    async def fake_resolve_tenant(_external_id):
        return None

    monkeypatch.setattr("app.fabric.adapters.resolve_internal_tenant_id", fake_resolve_tenant)

    with pytest.raises(Exception, match="not registered"):
        await cap.execute(CapabilityRequest(payload={}), ctx)


def test_descriptor_declares_the_connector_type_it_wraps():
    connector = FakeConnector(SchemaDescriptor(connector_type="fake", entities=[]))
    cap = SchemaCapability(connector, name="test.schema", title="t", description="d")
    assert cap.descriptor.supported_connector_types == ["fake"]
    assert cap.descriptor.permissions.mutating is False


# ── Registration against the real registry ────────────────────────────────────


@pytest.fixture(scope="module")
def registry() -> CapabilityRegistry:
    return build_capability_registry()


def test_schema_family_is_registered(registry):
    assert SCHEMA_FAMILY <= set(registry.names())


def test_schema_capabilities_satisfy_the_protocol(registry):
    for name in SCHEMA_FAMILY:
        assert isinstance(registry.resolve(name), Capability)


def test_schema_capabilities_share_permission_level_with_their_query_siblings(registry):
    """data.schema mirrors data.query's own permission level (empty required_roles == any
    authenticated tenant member) — schema introspection is not more sensitive than querying."""
    pairs = [
        ("data.schema", "data.query"),
        ("data.schema_dhis2", "data.query_dhis2"),
        ("research.schema", "research.query"),
        ("data.schema_rest_api", "data.query_rest_api"),
    ]
    for schema_name, query_name in pairs:
        schema_descriptor = registry.describe(schema_name, None)
        query_descriptor = registry.describe(query_name, None)
        assert schema_descriptor.permissions.required_roles == query_descriptor.permissions.required_roles
        assert is_authorized(schema_descriptor, ["org_admin"])


def test_schema_capabilities_declare_the_matching_connector_type(registry):
    assert registry.describe("data.schema", None).supported_connector_types == ["universal_sql"]
    assert registry.describe("data.schema_dhis2", None).supported_connector_types == ["dhis2"]
    assert registry.describe("research.schema", None).supported_connector_types == ["documents"]
    assert registry.describe("data.schema_rest_api", None).supported_connector_types == ["rest_api"]
