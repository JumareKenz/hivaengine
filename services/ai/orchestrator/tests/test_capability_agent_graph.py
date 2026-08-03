"""
Real exercise of the full capability-aware conversational path — mirrors
`test_action_approval_flow.py` exactly (same `MemorySaver`/`build_graph`/`astream` shape): builds
the actual compiled graph, runs a real `planner_node` -> real `route_node` ->
real `capability_agent_node` -> real `governance_gate_node`, faking only the two seams that would
otherwise need a live LLM provider and a live Postgres session (the selection call, and
`HostCapabilityInvoker.invoke`). Proves the whole point of this increment: a turn genuinely
completes through the capability registry with **no interrupt** — since every offered candidate
has `requires_approval=False`, governance_gate's existing pause mechanic never triggers.
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import json
import uuid

import pytest
from langgraph.checkpoint.memory import MemorySaver

from pydantic import BaseModel

from app.core.graph_state import GraphState, TurnInput, UserContext
from app.graph.build import build_graph
from shared.fabric.contracts import (
    CapabilityDescriptor,
    CapabilityHealth,
    CapabilityPermissions,
    CapabilityResult,
    HealthStatus,
    Stability,
)
from shared.fabric.registry import CapabilityRegistry
from shared.llm.client import LLMResponse, LLMUsage


def _fake_llm_response(content: str) -> LLMResponse:
    return LLMResponse(
        content=content,
        usage=LLMUsage(provider="fake", model="fake", prompt_tokens=1, completion_tokens=1, total_tokens=2, latency_ms=1),
    )


class _FakeInput(BaseModel):
    value: str = ""


class _FakeOutput(BaseModel):
    ok: bool = True


class _FakeCapability:
    """Enough to satisfy the Capability protocol for CapabilityHost.describe() — invocation
    itself is faked via HostCapabilityInvoker below, so .execute() is never really called."""

    def __init__(self, name: str) -> None:
        self.descriptor = CapabilityDescriptor(
            name=name, version="0.1.0", title=name, description=f"Test capability {name}.",
            category="test", stability=Stability.STABLE,
            permissions=CapabilityPermissions(),
            input_model=_FakeInput, output_model=_FakeOutput,
        )

    async def execute(self, request, ctx) -> CapabilityResult:
        return CapabilityResult(success=True, capability=self.descriptor.name, version=self.descriptor.version, output={})

    async def health(self) -> CapabilityHealth:
        return CapabilityHealth(status=HealthStatus.HEALTHY)


class _FakeSelectionRouter:
    """Fakes the LLM call inside select_capability_or_workflow."""

    def __init__(self, response: dict) -> None:
        self._response = response

    async def chat(self, messages, task, temperature=0.0):
        return json.dumps(self._response)

    async def chat_with_usage(self, messages, task, temperature=0.0):
        return _fake_llm_response(json.dumps(self._response))


class _FakeInvoker:
    def __init__(self, result: CapabilityResult) -> None:
        self._result = result
        self.calls: list[tuple[str, dict]] = []

    async def invoke(self, name, request, ctx, *, version=None):
        self.calls.append((name, dict(request.payload)))
        return self._result


def _initial_state(text: str) -> GraphState:
    return {
        "conversation_id": "conv-1",
        "tenant_id": "tenant-1",
        "user": UserContext(user_id="u1", tenant_id="tenant-1", roles=["org_admin"]),
        "turn_input": TurnInput(text=text),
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


async def test_a_capability_turn_completes_with_no_interrupt(monkeypatch):
    monkeypatch.setattr(
        "app.providers.model_router.get_model_router",
        lambda: _FakeSelectionRouter(
            {
                "kind": "capability",
                "name": "data.query",
                "payload": {"question": "how many facilities?"},
                "rationale": "structured data question",
                "direct_reply": None,
            }
        ),
    )
    fake_invoker = _FakeInvoker(
        CapabilityResult(
            success=True, capability="data.query", version="1.0.0",
            output={"answer": "There are 12 facilities.", "confidence": 0.8},
            correlation_id="corr-1",
        )
    )
    monkeypatch.setattr("app.fabric.adapters.HostCapabilityInvoker.invoke", fake_invoker.invoke)

    graph = build_graph(MemorySaver())
    thread_id = str(uuid.uuid4())
    config = {"configurable": {"thread_id": thread_id}}

    saw_interrupt = False
    async for update in graph.astream(_initial_state("how many facilities are there?"), config=config, stream_mode="updates"):
        if "__interrupt__" in update:
            saw_interrupt = True

    assert saw_interrupt is False  # the whole point: nothing offered can require approval

    state = await graph.aget_state(config)
    assert state.next == ()  # fully complete, no pause
    assert state.values["final_response"] == "There are 12 facilities."
    assert fake_invoker.calls == [("data.query", {"question": "how many facilities?"})]

    tool_calls = state.values["tool_calls"]
    assert len(tool_calls) == 1
    assert tool_calls[0].status == "succeeded"
    assert tool_calls[0].requires_approval is False

    trace = state.values["execution_trace"]
    assert trace["capabilities_invoked"] == 1
    assert trace["replan_rounds"] == 0
    assert trace["success"] is True
    assert trace["final_response"] == "There are 12 facilities."
    assert len(trace["llm_calls"]) >= 1  # the selection call, at minimum


async def test_a_none_turn_still_answers_directly_with_zero_tool_calls(monkeypatch):
    monkeypatch.setattr(
        "app.providers.model_router.get_model_router",
        lambda: _FakeSelectionRouter(
            {"kind": "none", "name": None, "payload": {}, "rationale": "just chatting", "direct_reply": "You're welcome!"}
        ),
    )

    graph = build_graph(MemorySaver())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    async for _ in graph.astream(_initial_state("thanks, that's all"), config=config, stream_mode="updates"):
        pass

    state = await graph.aget_state(config)
    assert state.next == ()
    assert state.values["final_response"] == "You're welcome!"
    assert state.values["tool_calls"] == []
    assert state.values["artifacts"] == []

    # A plain conversational reply still routes through governance_gate/trace, not a shortcut to
    # END — "every execution leaves a trace," including the zero-capability ones.
    trace = state.values["execution_trace"]
    assert trace["capabilities_invoked"] == 0
    assert trace["final_response"] == "You're welcome!"
    assert trace["success"] is True


async def test_a_plan_turn_completes_with_no_interrupt(monkeypatch):
    """The new path this increment adds: an ad hoc, LLM-composed multi-capability plan flows
    planner -> router -> capability_agent -> governance_gate exactly like a registered workflow
    does, with no interrupt — same safety property, one more selection kind."""
    from shared.fabric.composition import WorkflowDefinition, WorkflowStep

    async def always_enabled(self, name, version):
        return True

    monkeypatch.setattr("app.fabric.adapters.PostgresLifecycleStore.is_enabled", always_enabled)

    registry = CapabilityRegistry()
    registry.register(_FakeCapability("data.query"))
    registry.register(_FakeCapability("reporting.render"))
    monkeypatch.setattr("app.graph.nodes.capability_agent.get_capability_registry", lambda: registry)

    plan_definition = WorkflowDefinition(
        name="adhoc_test", version="0.0.0", title="Ad hoc plan", description="test",
        steps=[
            WorkflowStep(id="query", capability="data.query", input={"question": "$var.question"}, depends_on=[]),
            WorkflowStep(
                id="report", capability="reporting.render",
                input={"data": "$steps.query.data", "format": "csv"}, depends_on=["query"],
            ),
        ],
        read_only=True, required_permissions=[], expected_outputs=["query", "report"],
    ).model_dump(mode="json")

    # Fakes select_capability_or_workflow directly rather than the raw LLM JSON it parses — the
    # JSON-parsing/graph-construction path (_build_plan_selection) is already unit-tested in
    # test_capability_selection.py; this test's job is proving the GRAPH wires a plan through
    # end to end. A plain _FakeRouter still backs the post-execution summarization call
    # (_format_workflow_result's _summarize), so the run stays hermetic either way.
    async def fake_select(user_text, ctx, replan_context=None, **kwargs):
        from app.graph.nodes._capability_selection import Selection

        return Selection(
            kind="plan", payload={"question": "how many facilities?"},
            plan_definition=plan_definition, rationale="needs a query then a report",
        )

    monkeypatch.setattr("app.graph.nodes.planner.select_capability_or_workflow", fake_select)

    class _FakeRouter:
        async def chat_with_usage(self, messages, task, temperature=0.0):
            return _fake_llm_response("Found 12 facilities and rendered a CSV report.")

    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: _FakeRouter())

    results_by_name = {
        "data.query": CapabilityResult(
            success=True, capability="data.query", version="0.1.0",
            output={"answer": "12 facilities.", "data": [{"facility": "A"}]}, correlation_id="c1",
        ),
        "reporting.render": CapabilityResult(
            success=True, capability="reporting.render", version="0.1.0",
            output={"filename": "r.csv", "content_base64": "YWJj", "content_type": "text/csv"}, correlation_id="c2",
        ),
    }

    class _MultiInvoker:
        async def invoke(self, name, request, ctx, *, version=None):
            return results_by_name[name]

    monkeypatch.setattr("app.fabric.adapters.HostCapabilityInvoker.invoke", _MultiInvoker().invoke)

    graph = build_graph(MemorySaver())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    saw_interrupt = False
    async for update in graph.astream(_initial_state("how many facilities, and give me a report"), config=config, stream_mode="updates"):
        if "__interrupt__" in update:
            saw_interrupt = True

    assert saw_interrupt is False

    state = await graph.aget_state(config)
    assert state.next == ()
    assert state.values["tool_calls"][0].tool_name == "workflow:adhoc_test"
    assert state.values["tool_calls"][0].status == "succeeded"
    artifact_types = {a.type for a in state.values["artifacts"]}
    assert artifact_types == {"table", "document", "workflow_editor"}
    assert state.values["execution_trace"]["capabilities_invoked"] == 1


async def test_a_failed_round_replans_and_succeeds_on_the_second_attempt(monkeypatch):
    """The new loop this increment adds: round 1 selects a capability that fails, observe decides
    "replan", round 2 selects a genuinely different capability that succeeds — proving the whole
    capability_agent -> observe -> planner cycle wires together, with the second selection call
    genuinely receiving the first round's replan_context."""
    from shared.fabric.contracts import ErrorInfo

    from app.graph.nodes._capability_selection import Selection

    calls = {"n": 0}

    async def fake_select(user_text, ctx, replan_context=None, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            assert replan_context is None
            return Selection(kind="capability", name="data.query_dhis2", payload={"question": "x"}, rationale="try dhis2")
        assert replan_context is not None  # the round-1 failure genuinely reached round 2's call
        return Selection(kind="capability", name="data.query", payload={"question": "x"}, rationale="fallback to sql")

    monkeypatch.setattr("app.graph.nodes.planner.select_capability_or_workflow", fake_select)

    class _ObserveRouter:
        async def chat_with_usage(self, messages, task, temperature=0.0):
            return _fake_llm_response(json.dumps({"decision": "replan", "note": "no DHIS2 connection; try the SQL source instead"}))

    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: _ObserveRouter())

    results_by_name = {
        "data.query_dhis2": CapabilityResult(
            success=False, capability="data.query_dhis2", version="1.0.0",
            error=ErrorInfo(code="no_connection", message="requires a connection_id"),
        ),
        "data.query": CapabilityResult(
            success=True, capability="data.query", version="1.0.0",
            output={"answer": "There are 12 facilities.", "confidence": 0.8}, correlation_id="c2",
        ),
    }

    class _MultiInvoker:
        async def invoke(self, name, request, ctx, *, version=None):
            return results_by_name[name]

    monkeypatch.setattr("app.fabric.adapters.HostCapabilityInvoker.invoke", _MultiInvoker().invoke)

    graph = build_graph(MemorySaver())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    saw_interrupt = False
    async for update in graph.astream(_initial_state("how many facilities?"), config=config, stream_mode="updates"):
        if "__interrupt__" in update:
            saw_interrupt = True

    assert saw_interrupt is False

    state = await graph.aget_state(config)
    assert state.next == ()
    assert calls["n"] == 2
    tool_calls = state.values["tool_calls"]
    assert len(tool_calls) == 2
    assert tool_calls[0].tool_name == "data.query_dhis2" and tool_calls[0].status == "failed"
    assert tool_calls[1].tool_name == "data.query" and tool_calls[1].status == "succeeded"
    assert state.values["final_response"] == "There are 12 facilities."
    assert state.values["replan_count"] == 1

    trace = state.values["execution_trace"]
    assert trace["capabilities_invoked"] == 2
    assert trace["replan_rounds"] == 1
    assert len(trace["failures"]) == 1
    assert trace["failures"][0]["tool_name"] == "data.query_dhis2"
    assert len(trace["observe_decisions"]) == 1
    assert trace["observe_decisions"][0]["decision"] == "replan"
    assert len(trace["plan_rounds"]) == 2  # one per round — a real round-by-round record
    # Round 2 succeeded — state["error"] must not be left stuck at round 1's failure (a real bug
    # found while building this trace: the success branch didn't used to clear it explicitly).
    assert trace["success"] is True


async def test_ask_user_ends_the_turn_with_a_clarifying_question(monkeypatch):
    """A failure where nothing else available could substitute — observe decides "ask_user" and
    the turn ends after exactly one capability round, the clarifying question as final_response,
    not a raw error and not another loop iteration."""
    from shared.fabric.contracts import ErrorInfo

    from app.graph.nodes._capability_selection import Selection

    async def fake_select(user_text, ctx, replan_context=None, **kwargs):
        return Selection(kind="capability", name="data.query_dhis2", payload={"question": "x"}, rationale="try dhis2")

    monkeypatch.setattr("app.graph.nodes.planner.select_capability_or_workflow", fake_select)

    clarifying_question = "You don't have a DHIS2 connection configured yet — could you connect one, or point me at another data source?"

    class _ObserveRouter:
        async def chat_with_usage(self, messages, task, temperature=0.0):
            return _fake_llm_response(json.dumps({"decision": "ask_user", "note": clarifying_question}))

    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: _ObserveRouter())

    class _FailingInvoker:
        async def invoke(self, name, request, ctx, *, version=None):
            return CapabilityResult(
                success=False, capability="data.query_dhis2", version="1.0.0",
                error=ErrorInfo(code="no_connection", message="requires a connection_id"),
            )

    monkeypatch.setattr("app.fabric.adapters.HostCapabilityInvoker.invoke", _FailingInvoker().invoke)

    graph = build_graph(MemorySaver())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    saw_interrupt = False
    async for update in graph.astream(
        _initial_state("what's the trend in immunization coverage in our DHIS2 data?"), config=config, stream_mode="updates"
    ):
        if "__interrupt__" in update:
            saw_interrupt = True

    assert saw_interrupt is False

    state = await graph.aget_state(config)
    assert state.next == ()
    assert len(state.values["tool_calls"]) == 1  # no second round — ask_user ends the turn
    assert state.values["tool_calls"][0].status == "failed"
    assert state.values["final_response"] == clarifying_question

    trace = state.values["execution_trace"]
    assert trace["capabilities_invoked"] == 1
    assert len(trace["failures"]) == 1
    assert trace["observe_decisions"][0]["decision"] == "ask_user"
    assert trace["final_response"] == clarifying_question


async def test_replan_budget_is_enforced_not_an_infinite_loop(monkeypatch):
    """observe keeps proposing "replan" forever — the graph must still terminate, bounded by
    MAX_REPLAN_ROUNDS, ending on the last honest failure apology rather than looping."""
    from shared.fabric.contracts import ErrorInfo

    from app.graph.build import MAX_REPLAN_ROUNDS
    from app.graph.nodes._capability_selection import Selection

    async def fake_select(user_text, ctx, replan_context=None, **kwargs):
        return Selection(kind="capability", name="data.query_dhis2", payload={"question": "x"}, rationale="try dhis2")

    monkeypatch.setattr("app.graph.nodes.planner.select_capability_or_workflow", fake_select)

    class _AlwaysReplanRouter:
        async def chat_with_usage(self, messages, task, temperature=0.0):
            return _fake_llm_response(json.dumps({"decision": "replan", "note": "try again"}))

    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: _AlwaysReplanRouter())

    class _AlwaysFailingInvoker:
        async def invoke(self, name, request, ctx, *, version=None):
            return CapabilityResult(
                success=False, capability="data.query_dhis2", version="1.0.0",
                error=ErrorInfo(code="no_connection", message="requires a connection_id"),
            )

    monkeypatch.setattr("app.fabric.adapters.HostCapabilityInvoker.invoke", _AlwaysFailingInvoker().invoke)

    graph = build_graph(MemorySaver())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    saw_interrupt = False
    async for update in graph.astream(_initial_state("what's our DHIS2 trend?"), config=config, stream_mode="updates"):
        if "__interrupt__" in update:
            saw_interrupt = True

    assert saw_interrupt is False

    state = await graph.aget_state(config)
    assert state.next == ()  # terminates, does not hang
    assert len(state.values["tool_calls"]) == MAX_REPLAN_ROUNDS + 1  # original attempt + every retry
    assert all(c.status == "failed" for c in state.values["tool_calls"])
    assert state.values["replan_count"] == MAX_REPLAN_ROUNDS
    assert "wasn't able to do that" in state.values["final_response"]

    trace = state.values["execution_trace"]
    assert trace["capabilities_invoked"] == MAX_REPLAN_ROUNDS + 1
    assert len(trace["failures"]) == MAX_REPLAN_ROUNDS + 1
    assert trace["replan_rounds"] == MAX_REPLAN_ROUNDS
    assert trace["success"] is False  # every round genuinely failed — an honest apology, not a success
