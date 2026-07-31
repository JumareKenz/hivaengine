"""
The whole point of this test file: prove the Data Agent has zero health-sector assumptions by
running it against a connector for a domain HIVA has never touched (retail inventory). If
answering this question required editing app/graph/nodes/data_agent.py, app/tools/registry.py,
or app/tools/connectors/base.py, the domain-agnostic claim in the blueprint would be false.
Nothing here imports or references DHIS2/health vocabulary.
"""

import pytest

from app.core.graph_state import (
    AgentName,
    ExecutionPlan,
    GraphState,
    PlanStep,
    RoutingDecision,
    TurnInput,
    UserContext,
)
from app.graph.nodes.data_agent import data_agent_node
from app.tools import registry as registry_module
from app.tools.connectors.base import ConnectorContext, ConnectorQueryResult


class FakeRetailInventoryConnector:
    """A stand-in for a real connector to some retailer's inventory database — a domain HIVA's
    existing code has never modeled. Implements the same Connector protocol DHIS2 and
    UniversalSql do; that's the entire proof."""

    connector_type = "fake_retail_inventory"

    async def fetch_schema(self, ctx: ConnectorContext):
        raise NotImplementedError("not exercised by this test")

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
        return ConnectorQueryResult(
            success=True,
            answer="3 SKUs are below their reorder threshold.",
            data=[{"sku": "A1", "qty": 2}, {"sku": "B7", "qty": 0}, {"sku": "C3", "qty": 4}],
            row_count=3,
            query_used="SELECT sku, qty FROM inventory WHERE qty < reorder_threshold",
            confidence=0.91,
            execution_ms=42,
            source="fake_retail_inventory",
        )

    async def test_connection(self, ctx: ConnectorContext) -> bool:
        return True


@pytest.fixture(autouse=True)
def _tool_registry_with_fake_connector():
    """Fresh registry per test with the fake connector registered alongside the real ones —
    proves the two never collide and selection is purely by connector_type."""
    connectors = registry_module.build_default_connector_registry()
    connectors.register(FakeRetailInventoryConnector())
    registry_module._tool_registry = registry_module.ToolRegistry(connectors)
    yield
    registry_module._tool_registry = None


def _base_state(connector_type: str) -> GraphState:
    goal = "which SKUs are low on stock?"
    return {
        "conversation_id": "conv-1",
        "tenant_id": "tenant-retail-co",
        "user": UserContext(user_id="u1", tenant_id="tenant-retail-co", roles=[]),
        "turn_input": TurnInput(text=goal, connector_hint=connector_type),
        "intent": None,
        "plan": ExecutionPlan(
            steps=[PlanStep(step_id="s1", agent=AgentName.DATA, goal=goal)],
            rationale="test",
        ),
        "routing_decision": RoutingDecision(
            agent=AgentName.DATA,
            params={"connector_type": connector_type, "connection_id": None},
            reason="test",
        ),
        "agent_outputs": {},
        "tool_calls": [],
        "artifacts": [],
        "reasoning_trace": [],
        "approval": None,
        "final_response": None,
        "error": None,
    }


async def test_data_agent_answers_correctly_from_a_non_health_connector():
    state = _base_state("fake_retail_inventory")

    update = await data_agent_node(state)

    assert update["final_response"] == "3 SKUs are below their reorder threshold."
    assert update["tool_calls"][0].status == "succeeded"
    assert update["tool_calls"][0].tool_name == "query_data"
    assert update["artifacts"][0].type == "table"
    assert update["artifacts"][0].spec["source_connector"] == "fake_retail_inventory"

    agent_output = update["agent_outputs"][AgentName.DATA.value]
    assert agent_output.confidence == 0.91
    assert agent_output.sources == ["fake_retail_inventory"]


async def test_data_agent_surfaces_connector_failure_without_crashing():
    class FailingConnector(FakeRetailInventoryConnector):
        connector_type = "failing_connector"

        async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
            return ConnectorQueryResult(success=False, error="upstream timed out", source="failing_connector")

    connectors = registry_module.build_default_connector_registry()
    connectors.register(FailingConnector())
    registry_module._tool_registry = registry_module.ToolRegistry(connectors)

    state = _base_state("failing_connector")
    update = await data_agent_node(state)

    assert update["error"] == "upstream timed out"
    assert "upstream timed out" in update["final_response"]
    assert update["tool_calls"][0].status == "failed"
