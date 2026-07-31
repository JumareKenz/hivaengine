"""
Proves research_agent_node correctly reports AgentName.RESEARCH and defaults to the "documents"
connector — the counterpart to test_data_agent_domain_agnostic.py, sharing the same execution
body (_shared_query_agent.py) but a different agent identity and default connector.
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
from app.graph.nodes.research_agent import research_agent_node
from app.tools import registry as registry_module
from app.tools.connectors.base import ConnectorContext, ConnectorQueryResult


class FakeDocsConnector:
    connector_type = "documents"

    async def fetch_schema(self, ctx: ConnectorContext):
        raise NotImplementedError("not exercised by this test")

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
        return ConnectorQueryResult(
            success=True,
            answer="The waiting period is 30 days after enrollment.",
            data=[{"document_id": "d1", "filename": "policy.pdf"}],
            row_count=1,
            confidence=0.8,
            execution_ms=200,
            source="chatbot_platform.rag_engine",
        )

    async def test_connection(self, ctx: ConnectorContext) -> bool:
        return True


@pytest.fixture(autouse=True)
def _tool_registry_with_fake_docs_connector():
    connectors = registry_module.ConnectorRegistry()
    connectors.register(FakeDocsConnector())
    registry_module._tool_registry = registry_module.ToolRegistry(connectors)
    yield
    registry_module._tool_registry = None


def _base_state() -> GraphState:
    goal = "what does the enrollment policy say about waiting periods?"
    return {
        "conversation_id": "conv-1",
        "tenant_id": "tenant-1",
        "user": UserContext(user_id="u1", tenant_id="tenant-1", roles=[]),
        "turn_input": TurnInput(text=goal),
        "intent": None,
        "plan": ExecutionPlan(
            steps=[PlanStep(step_id="s1", agent=AgentName.RESEARCH, goal=goal)],
            rationale="test",
        ),
        # No explicit connector_type — proves the RESEARCH default ("documents") kicks in even
        # when routing_decision.params omits it, not only when the router set it explicitly.
        "routing_decision": RoutingDecision(agent=AgentName.RESEARCH, params={}, reason="test"),
        "agent_outputs": {},
        "tool_calls": [],
        "artifacts": [],
        "reasoning_trace": [],
        "approval": None,
        "final_response": None,
        "error": None,
    }


async def test_research_agent_answers_from_documents_connector():
    state = _base_state()

    update = await research_agent_node(state)

    assert update["final_response"] == "The waiting period is 30 days after enrollment."
    assert update["tool_calls"][0].agent == AgentName.RESEARCH
    agent_output = update["agent_outputs"][AgentName.RESEARCH.value]
    assert agent_output.agent == AgentName.RESEARCH
    assert agent_output.sources == ["chatbot_platform.rag_engine"]
