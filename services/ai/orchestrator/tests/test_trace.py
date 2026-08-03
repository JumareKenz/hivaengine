"""
`trace_node` — pure state summarization (no I/O, no LLM call) assembling the structured
per-turn execution trace: goal, plan history, tool calls, failures, observe decisions,
capabilities invoked, and real LLM token/latency usage. Never fabricates `cost_usd` — no
per-token pricing table exists anywhere in this codebase.
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

from datetime import datetime, timedelta, timezone

import pytest

from app.core.graph_state import AgentName, ToolCall, TurnInput, UserContext
from app.graph.nodes.trace import trace_node


def _tool_call(name: str, status: str) -> ToolCall:
    return ToolCall(call_id=f"c-{name}", tool_name=name, agent=AgentName.CAPABILITY, input={}, status=status)


def _state(**overrides) -> dict:
    base = {
        "turn_input": TurnInput(text="find anomalies and report them"),
        "user": UserContext(user_id="u1", tenant_id="external-org-1", roles=["org_admin"]),
        "tool_calls": [],
        "llm_calls": [],
        "plan_history": [],
        "observe_log": [],
        "replan_count": 0,
        "final_response": "done",
        "error": None,
        "turn_started_at": None,
    }
    base.update(overrides)
    return base


@pytest.mark.asyncio
class TestTraceNode:
    async def test_assembles_a_full_trace_from_two_rounds(self):
        plan_round_1 = {"steps": [{"agent": "capability"}], "rationale": "try dhis2"}
        plan_round_2 = {"steps": [{"agent": "capability"}], "rationale": "try sql instead"}
        state = _state(
            plan_history=[plan_round_1, plan_round_2],
            tool_calls=[_tool_call("data.query_dhis2", "failed"), _tool_call("data.query", "succeeded")],
            observe_log=[{"round": 1, "decision": "replan", "note": "try sql instead"}],
            replan_count=1,
            llm_calls=[
                {"purpose": "selection", "provider": "groq", "model": "m", "prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120, "latency_ms": 50},
                {"purpose": "observe", "provider": "groq", "model": "m", "prompt_tokens": 40, "completion_tokens": 10, "total_tokens": 50, "latency_ms": 20},
            ],
            final_response="There are 12 facilities.",
        )

        update = await trace_node(state)
        trace = update["execution_trace"]

        assert trace["goal"] == "find anomalies and report them"
        assert trace["tenant_id"] == "external-org-1"
        assert trace["user_id"] == "u1"
        assert trace["roles"] == ["org_admin"]
        assert "bearer_token" not in trace  # never persisted — see module docstring
        assert trace["initial_plan"] == plan_round_1
        assert trace["plan_rounds"] == [plan_round_1, plan_round_2]
        assert len(trace["tool_calls"]) == 2
        assert len(trace["failures"]) == 1
        assert trace["failures"][0]["tool_name"] == "data.query_dhis2"
        assert trace["observe_decisions"] == [{"round": 1, "decision": "replan", "note": "try sql instead"}]
        assert trace["replan_rounds"] == 1
        assert trace["capabilities_invoked"] == 2
        assert trace["total_tokens"] == 170
        assert trace["cost_usd"] is None  # never fabricated — no real pricing table exists
        assert trace["final_response"] == "There are 12 facilities."
        assert trace["success"] is True

    async def test_error_makes_success_false(self):
        state = _state(error="something failed")
        update = await trace_node(state)
        assert update["execution_trace"]["success"] is False

    async def test_empty_plan_history_gives_none_initial_plan(self):
        state = _state()  # kind="none" conversational turn — never planned a capability step
        update = await trace_node(state)
        trace = update["execution_trace"]
        assert trace["initial_plan"] is None
        assert trace["capabilities_invoked"] == 0
        assert trace["total_tokens"] == 0

    async def test_total_latency_computed_from_turn_started_at(self):
        started = datetime.now(timezone.utc) - timedelta(milliseconds=250)
        state = _state(turn_started_at=started)
        update = await trace_node(state)
        latency = update["execution_trace"]["total_latency_ms"]
        assert latency is not None
        assert latency >= 200  # real elapsed time, not fabricated

    async def test_missing_turn_started_at_degrades_to_none_not_a_crash(self):
        state = _state(turn_started_at=None)  # every pre-observability-increment state fixture
        update = await trace_node(state)
        assert update["execution_trace"]["total_latency_ms"] is None
