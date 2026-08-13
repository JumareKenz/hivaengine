"""
THE load-bearing proof for ADR-011's entire premise: PHI protection applied via
`build_default_connector_registry()` (`PhiRedactingConnector` wrapping) holds through the
conversational graph's own call path — `QueryDataTool.call()` — not only through the capability
API's `ConnectorCapability.execute()`.

Context: the initial design considered inserting the de-identification transform inside
`ConnectorCapability.execute()` alone. A design review caught that `QueryDataTool.call()`
(app/tools/registry.py, called by `data_agent_node`/`research_agent_node` — i.e. every ordinary
chat conversation) invokes `connector.query(...)` directly, with zero shared code with
`ConnectorCapability`. Wrapping at the `Connector` level instead (registered once, in
`build_default_connector_registry()`) was the fix. This file is the test that would have caught
the original design's gap, and the one that must never be allowed to regress.
"""

import uuid

import pytest
from sqlalchemy import delete

from app.core.database import async_session
from app.core.phi_vault_database import phi_vault_session
from app.models.connection import Connection
from app.models.phi_classification import PhiColumnClassification
from app.models.phi_token_vault import PhiTenantKey, PhiTokenVault
from app.models.tenant import Tenant
from app.repositories.connection_repo import ConnectionRepository
from app.repositories.tenant_repo import TenantRepository
from app.tools.connectors.base import ConnectorContext, ConnectorQueryResult, SchemaDescriptor
from app.tools.connectors.phi_redacting import PhiRedactingConnector
from app.tools.registry import ConnectorRegistry, QueryDataInput, QueryDataTool, ToolContext
from app.core.graph_state import UserContext


class FakeHospitalConnector:
    connector_type = "universal_sql"

    def __init__(self) -> None:
        self.result = ConnectorQueryResult(
            success=True,
            answer="The patient Amina Bello (NIN 12345678901) was admitted with diagnosis A09.",
            data=[{"name": "Amina Bello", "nin": "12345678901", "diagnosis_code": "A09"}],
            row_count=1,
        )

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor:
        return SchemaDescriptor(connector_type=self.connector_type)

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
        return self.result

    async def test_connection(self, ctx: ConnectorContext) -> bool:
        return True


@pytest.fixture
async def tenant_and_connection():
    org_id = f"test-org-{uuid.uuid4()}"
    async with async_session() as session:
        tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(org_id)
        connection = await ConnectionRepository(session).create(
            tenant_id=tenant.tenant_id, connector_type="universal_sql",
            display_name="Test Hospital DB", config={}, secret_encrypted=None,
        )
        await session.commit()
        tenant_id, connection_id = tenant.tenant_id, connection.connection_id

    yield org_id, tenant_id, connection_id

    async with async_session() as session:
        await session.execute(delete(PhiColumnClassification).where(PhiColumnClassification.tenant_id == tenant_id))
        await session.execute(delete(Connection).where(Connection.connection_id == connection_id))
        await session.execute(delete(Tenant).where(Tenant.tenant_id == tenant_id))
        await session.commit()

    async with phi_vault_session() as session:
        await session.execute(delete(PhiTokenVault).where(PhiTokenVault.tenant_id == tenant_id))
        await session.execute(delete(PhiTenantKey).where(PhiTenantKey.tenant_id == tenant_id))
        await session.commit()


async def _confirm(tenant_id, connection_id, column_name, classification, strategy):
    async with async_session() as session:
        session.add(
            PhiColumnClassification(
                tenant_id=tenant_id, connection_id=connection_id, entity_name="patients",
                column_name=column_name, classification=classification, transform_strategy=strategy,
                suggested_by="human", confirmed=True,
            )
        )
        await session.commit()


async def test_query_data_tool_the_conversational_graphs_own_path_is_protected(tenant_and_connection):
    """Confirmed PHI classification exists. Query through QueryDataTool — the conversational
    graph's actual tool-calling entry point, NOT ConnectorCapability — and confirm the raw values
    never reach the caller, exactly as they would not through the capability API."""
    org_id, tenant_id, connection_id = tenant_and_connection
    await _confirm(tenant_id, connection_id, "name", "direct_identifier", "pseudonymize")
    await _confirm(tenant_id, connection_id, "nin", "direct_identifier", "pseudonymize")

    registry = ConnectorRegistry()
    registry.register(PhiRedactingConnector(FakeHospitalConnector()))
    tool = QueryDataTool(registry)

    ctx = ToolContext(
        tenant_id=str(tenant_id),
        user=UserContext(user_id="user-1", tenant_id=org_id, roles=["org_admin"]),
        connection_id=str(connection_id),
    )

    output = await tool.call(QueryDataInput(question="who was admitted").model_dump(), ctx)

    assert output.result.success is True
    assert output.result.data[0]["name"] != "Amina Bello"
    assert output.result.data[0]["name"].startswith("phi_tok_")
    assert output.result.data[0]["nin"] != "12345678901"
    assert output.result.data[0]["diagnosis_code"] == "A09"

    # The narrated answer — what actually reaches the chat reply verbatim per
    # _shared_query_agent.py — must not carry the raw values either.
    assert "Amina Bello" not in output.result.answer
    assert "12345678901" not in output.result.answer


async def test_query_data_tool_default_connection_path_is_also_protected(tenant_and_connection):
    """ctx.connection_id=None (the tenant-default path — the common case for a conversational
    question with no explicit data-source picked) must still resolve the right connection's
    policy, not silently skip protection because no id was supplied this turn."""
    org_id, tenant_id, connection_id = tenant_and_connection
    await _confirm(tenant_id, connection_id, "name", "direct_identifier", "pseudonymize")

    registry = ConnectorRegistry()
    registry.register(PhiRedactingConnector(FakeHospitalConnector()))
    tool = QueryDataTool(registry)

    ctx = ToolContext(
        tenant_id=str(tenant_id),
        user=UserContext(user_id="user-1", tenant_id=org_id, roles=["org_admin"]),
        connection_id=None,
    )

    output = await tool.call(QueryDataInput(question="who was admitted").model_dump(), ctx)
    assert output.result.data[0]["name"] != "Amina Bello"


async def test_unclassified_column_still_protected_via_heuristic_through_this_path_too(tenant_and_connection):
    """No confirmed classification at all — the fail-closed name-heuristic fallback must also hold
    through QueryDataTool, not just through the capability API (test_phi_redacting_connector.py
    already proves this for the capability-API path; this is the matching proof for the
    conversational path, since the choke point is meant to be identical for both)."""
    org_id, tenant_id, connection_id = tenant_and_connection

    registry = ConnectorRegistry()
    registry.register(PhiRedactingConnector(FakeHospitalConnector()))
    tool = QueryDataTool(registry)

    ctx = ToolContext(
        tenant_id=str(tenant_id),
        user=UserContext(user_id="user-1", tenant_id=org_id, roles=["org_admin"]),
        connection_id=str(connection_id),
    )

    output = await tool.call(QueryDataInput(question="who was admitted").model_dump(), ctx)
    # "nin" matches the DIRECT_IDENTIFIER_COLUMN_HINTS heuristic even with zero confirmed rows.
    assert output.result.data[0]["nin"] != "12345678901"
    assert output.result.data[0]["nin"].startswith("phi_tok_")
