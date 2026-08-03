"""
Real exercise of the human-in-the-loop pause/resume mechanic — builds the actual compiled graph
(app/graph/build.py) with a real LangGraph checkpointer and drives it through
`astream`/`Command(resume=...)`, proving the graph genuinely pauses (`state.next` non-empty,
`GraphInterrupt` surfaced as a `__interrupt__` chunk) rather than the Phase A `ApprovalState`
marker, which was structurally present but never actually stopped execution.

Uses `MemorySaver` (fast, in-process) rather than `AsyncPostgresSaver` — the pause/resume
mechanic itself is checkpointer-agnostic; Postgres-specific durability is already covered by
tests/test_audit_chain.py and the manual cross-instance verification in task #25.
"""

import json
import uuid

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.core.graph_state import AgentName, GraphState, TurnInput, UserContext
from app.graph.build import build_graph
from app.tools import registry as registry_module
from app.tools.connectors.base import ConnectorContext, ConnectorQueryResult
from app.tools.connectors.rest_api import MutationPlan, RestApiConnector
from app.tools.connectors.credential_resolver import ResolvedConnection


class _FakeCredentialResolver:
    def __init__(self, config: dict) -> None:
        self._resolved = ResolvedConnection(config=config)

    async def resolve(self, tenant_id: str, *, connection_id: str | None = None) -> ResolvedConnection:
        return self._resolved


class _FakeRouter:
    """Fakes the LLM planning call inside RestApiConnector.plan_mutation."""

    def __init__(self, plan: dict) -> None:
        self._plan = plan

    async def chat(self, messages, task, temperature=0.0):
        return json.dumps(self._plan)


class _RecordingHttpConnector(RestApiConnector):
    """Same connector, but records every executed mutation instead of hitting the network —
    proves execute_mutation only ever runs after approval, exactly once."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.executed_calls: list = []

    async def execute_mutation(self, plan, ctx):
        plan = MutationPlan.model_validate(plan)
        self.executed_calls.append(plan)
        return ConnectorQueryResult(
            success=True,
            answer=f"Done — {plan.summary}",
            data=[{"id": "order-123"}],
            row_count=1,
            query_used=f"{plan.method} {plan.url}",
            confidence=1.0,
            source="rest_api",
        )


@pytest.fixture
def fake_connector():
    connector = _RecordingHttpConnector(
        credential_resolver=_FakeCredentialResolver(
            config={
                "base_url": "http://fake-crm.internal",
                "endpoints": [
                    {"name": "create_order", "method": "POST", "path": "/orders", "params": ["sku", "qty"]}
                ],
            }
        )
    )
    connectors = registry_module.ConnectorRegistry()
    connectors.register(connector)
    registry_module._tool_registry = registry_module.ToolRegistry(connectors)
    yield connector
    registry_module._tool_registry = None


@pytest.fixture(autouse=True)
def fake_llm(monkeypatch):
    fake_router = _FakeRouter({"endpoint": "create_order", "params": {"sku": "A1", "qty": 3}, "summary": "Create an order for 3x A1"})
    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake_router)


def _initial_state(thread_text: str = "create an order for 3 units of A1") -> GraphState:
    return {
        "conversation_id": "conv-1",
        "tenant_id": "tenant-1",
        "user": UserContext(user_id="u1", tenant_id="tenant-1", roles=[]),
        "turn_input": TurnInput(text=thread_text, wants_action=True),
        "intent": None,
        "plan": None,
        "routing_decision": None,
        "agent_outputs": {},
        "tool_calls": [],
        "artifacts": [],
        "reasoning_trace": [],
        "approval": None,
        "final_response": None,
        "error": None,
    }


async def test_graph_genuinely_pauses_before_executing_the_mutation(fake_connector):
    graph = build_graph(MemorySaver())
    thread_id = str(uuid.uuid4())
    config = {"configurable": {"thread_id": thread_id}}

    saw_interrupt = False
    async for update in graph.astream(_initial_state(), config=config, stream_mode="updates"):
        if "__interrupt__" in update:
            saw_interrupt = True

    assert saw_interrupt is True
    assert fake_connector.executed_calls == []  # must NOT have executed yet

    state = await graph.aget_state(config)
    assert state.next != ()  # graph is genuinely paused, not finished
    assert len(state.interrupts) == 1
    proposed = state.interrupts[0].value["proposed_action"]
    assert proposed["endpoint_name"] == "create_order"
    assert proposed["params"] == {"sku": "A1", "qty": 3}

    pending_call = state.values["tool_calls"][0]
    assert pending_call.status == "pending_approval"
    assert pending_call.requires_approval is True


async def test_approving_resumes_and_executes_exactly_once(fake_connector):
    from langgraph.types import Command

    graph = build_graph(MemorySaver())
    thread_id = str(uuid.uuid4())
    config = {"configurable": {"thread_id": thread_id}}

    async for _ in graph.astream(_initial_state(), config=config, stream_mode="updates"):
        pass

    async for _ in graph.astream(Command(resume={"approved": True}), config=config, stream_mode="updates"):
        pass

    assert len(fake_connector.executed_calls) == 1
    assert fake_connector.executed_calls[0].endpoint_name == "create_order"

    state = await graph.aget_state(config)
    assert state.next == ()  # fully complete now
    tool_calls = state.values["tool_calls"]
    assert len(tool_calls) == 2  # proposal + outcome, same call_id
    assert tool_calls[0].call_id == tool_calls[1].call_id
    assert tool_calls[0].status == "pending_approval"
    assert tool_calls[1].status == "succeeded"
    assert "Done" in state.values["final_response"]


async def test_rejecting_resumes_without_ever_executing(fake_connector):
    from langgraph.types import Command

    graph = build_graph(MemorySaver())
    thread_id = str(uuid.uuid4())
    config = {"configurable": {"thread_id": thread_id}}

    async for _ in graph.astream(_initial_state(), config=config, stream_mode="updates"):
        pass

    async for _ in graph.astream(Command(resume={"approved": False}), config=config, stream_mode="updates"):
        pass

    assert fake_connector.executed_calls == []  # never executed

    state = await graph.aget_state(config)
    tool_calls = state.values["tool_calls"]
    assert tool_calls[-1].status == "rejected"
    assert "won't carry out" in state.values["final_response"]
