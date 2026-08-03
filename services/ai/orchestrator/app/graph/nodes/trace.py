"""
Planner observability — runs once, after `governance_gate`, on every path (data/research/
capability/action/unimplemented), assembling everything the turn actually did into one structured
`execution_trace` dict: the goal, every round's plan, every tool call (successes and failures),
every observe decision, total capabilities invoked, and real per-LLM-call token/latency numbers.

Pure state summarization — no I/O, no LLM call, so it adds negligible cost on every turn. Never
persisted by this node itself: no node in app/graph/nodes/ opens a DB session for its own state,
that stays app/api/v2/conversations.py's job (see `_persist_turn_outcome`), same separation this
codebase already keeps everywhere else.

`cost_usd` is always `None` — no per-token pricing table exists anywhere in this codebase, and
this project's standing discipline is to never fabricate a number that isn't real (see
StepEvidence.confidence, CapabilityDescriptor.cost_estimate_usd for the same posture elsewhere).

Also captures `tenant_id`/`user_id`/`roles` — makes a trace self-contained enough to actually
replay later (see scripts/replay_and_evaluate.py) without a separate join back to `conversations`.
Deliberately does NOT capture `bearer_token`: persisting a short-lived session credential for later
reuse would be a real security regression, not a convenience — a replay runs without one, and a
capability that genuinely needs one (PDF/PPTX rendering, DHIS2) honestly fails on replay instead.
"""

from datetime import datetime, timezone

from app.core.graph_state import GraphState


async def trace_node(state: GraphState) -> dict:
    tool_calls = state.get("tool_calls") or []
    llm_calls = state.get("llm_calls") or []
    plan_history = state.get("plan_history") or []

    turn_started_at = state.get("turn_started_at")
    total_latency_ms = None
    if isinstance(turn_started_at, datetime):
        total_latency_ms = int((datetime.now(timezone.utc) - turn_started_at).total_seconds() * 1000)

    trace = {
        "goal": state["turn_input"].text,
        "tenant_id": state["user"].tenant_id,  # external org id, matching capability_context_from_state's convention
        "user_id": state["user"].user_id,
        "roles": state["user"].roles,
        "initial_plan": plan_history[0] if plan_history else None,
        "plan_rounds": plan_history,
        "tool_calls": [c.model_dump(mode="json") for c in tool_calls],
        "failures": [c.model_dump(mode="json") for c in tool_calls if c.status == "failed"],
        "observe_decisions": state.get("observe_log") or [],
        "replan_rounds": state.get("replan_count", 0),
        "capabilities_invoked": len(tool_calls),
        "llm_calls": llm_calls,
        "total_tokens": sum(c.get("total_tokens") or 0 for c in llm_calls),
        "cost_usd": None,
        "final_response": state.get("final_response"),
        "error": state.get("error"),
        "success": state.get("error") is None,
        "total_latency_ms": total_latency_ms,
    }
    return {"execution_trace": trace}
