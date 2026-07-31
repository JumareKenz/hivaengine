"""
Proposes a state-changing action but never executes it — that's the entire point. Builds a
`ToolCall` with `status="pending_approval"` and `requires_approval=True`, which
governance_gate.py detects and turns into a real LangGraph `interrupt()` (a genuine graph pause,
checkpointed to Postgres — not the Phase A `ApprovalState` marker that was structurally present
but never actually paused anything).

Connector-agnostic: any connector exposing `plan_mutation`/`execute_mutation` (rest_api.py,
reporting.py — not part of the base Connector Protocol, since only some connectors support
mutations) works here without this file knowing which one it's driving. Router picks the
connector via `connector_hint` on an action turn (defaulting to rest_api), same as any other
turn — see router.py's wants_action branch.
"""

import time
import uuid

from app.core.graph_state import (
    AgentName,
    ApprovalState,
    GraphState,
    ReasoningStep,
    ToolCall,
)
from app.tools.registry import get_tool_registry


async def action_agent_node(state: GraphState) -> dict:
    plan = state["plan"]
    assert plan is not None and plan.steps, "action_agent_node reached with no plan step"
    step = plan.steps[0]

    routing = state["routing_decision"]
    connector_type = (routing.params.get("connector_type") if routing else None) or "rest_api"
    connector = get_tool_registry().connectors.get(connector_type)
    from app.tools.connectors.base import ConnectorContext

    ctx = ConnectorContext(
        tenant_id=state["tenant_id"],
        connection_id=(routing.params.get("connection_id") if routing else None),
        user_bearer_token=state["user"].bearer_token,
    )

    call_id = str(uuid.uuid4())
    started = time.monotonic()

    try:
        mutation_plan = await connector.plan_mutation(step.goal, ctx)
    except Exception as exc:  # noqa: BLE001 — a bad/unplannable action must not crash the graph
        return {
            "tool_calls": [
                ToolCall(
                    call_id=call_id,
                    tool_name="execute_action",
                    agent=AgentName.DATA,
                    input={"instruction": step.goal},
                    status="failed",
                    error=str(exc),
                    requires_approval=True,
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
            ],
            "reasoning_trace": [
                ReasoningStep(
                    step="action_planning",
                    detail=f"Could not plan a state-changing action: {exc!r}",
                    agent=AgentName.DATA,
                )
            ],
            "final_response": f"I couldn't work out how to do that: {exc}",
            "error": str(exc),
        }

    tool_call = ToolCall(
        call_id=call_id,
        tool_name="execute_action",
        agent=AgentName.DATA,
        input={"instruction": step.goal},
        output={"proposed_action": mutation_plan.model_dump(mode="json")},
        status="pending_approval",
        requires_approval=True,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    approval = ApprovalState(
        approval_id=call_id,
        status="pending",
        risk_score=1.0,
        reasons=[f"State-changing action via {connector_type!r} requires approval: {mutation_plan.summary}"],
        pending_action=tool_call.model_dump(mode="json"),
    )
    return {
        "tool_calls": [tool_call],
        "approval": approval,
        "reasoning_trace": [
            ReasoningStep(
                step="action_planning",
                detail=f"Proposed: {mutation_plan.summary} — awaiting approval.",
                agent=AgentName.DATA,
                confidence=1.0,
            )
        ],
    }
