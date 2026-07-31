"""
Blueprint 07-auth-multitenancy-governance.md §7.3 — generalized from chatbot_platform's
claims-vetting engine's shape (deterministic checks -> risk score -> human sign-off if above
threshold) into a gate every plan passes through, not just claims.

Phase A/B: query_data (Data/Research Agents) is read-only, so it never reaches the pause branch
below. The one tool that does — execute_action (app/graph/nodes/action_agent.py) — is proposed,
never executed, before this node runs; this node is what actually pauses the graph via
LangGraph's `interrupt()` (a real, checkpointed pause — the process can restart and the paused
turn survives, see app/main.py's AsyncPostgresSaver wiring) and, once a human resumes it with a
decision, either executes the proposed action for real or records the rejection. Both outcomes
land in state["tool_calls"] as a SECOND entry sharing the proposal's call_id — see
core/graph_state.py's ToolCall docstring for why that's the correct audit shape, not a bug.

Connector-agnostic, same as action_agent.py: resolves whichever connector proposed the pending
action (routing_decision.params["connector_type"] — rest_api, reporting, ...) and calls its
execute_mutation(dict, ctx) with the raw proposed_action dict, never importing a
connector-specific plan type. Adding a new mutation-capable connector never touches this file.
"""

import time
import uuid

from langgraph.types import interrupt

from app.core.graph_state import AgentName, ArtifactRef, GraphState, ReasoningStep, ToolCall
from app.tools.registry import get_tool_registry


def _pending_approval_call(state: GraphState) -> ToolCall | None:
    for call in reversed(state.get("tool_calls", [])):
        if call.requires_approval and call.status == "pending_approval":
            return call
    return None


async def governance_gate_node(state: GraphState) -> dict:
    pending = _pending_approval_call(state)
    if pending is None:
        return {
            "reasoning_trace": [
                ReasoningStep(
                    step="governance",
                    detail="No state-changing actions this turn — approval gate not triggered.",
                    agent=AgentName.GOVERNANCE,
                    confidence=1.0,
                )
            ]
        }

    decision = interrupt(
        {
            "call_id": pending.call_id,
            "tool_name": pending.tool_name,
            "proposed_action": (pending.output or {}).get("proposed_action"),
        }
    )
    approved = bool(isinstance(decision, dict) and decision.get("approved"))

    if not approved:
        return {
            "tool_calls": [
                ToolCall(
                    call_id=pending.call_id,
                    tool_name=pending.tool_name,
                    agent=pending.agent,
                    input=pending.input,
                    status="rejected",
                    requires_approval=True,
                )
            ],
            "reasoning_trace": [
                ReasoningStep(
                    step="governance",
                    detail=f"Action {pending.call_id} was not approved — not executed.",
                    agent=AgentName.GOVERNANCE,
                )
            ],
            "final_response": "Understood — I won't carry out that action.",
        }

    from app.tools.connectors.base import ConnectorContext

    routing = state["routing_decision"]
    connector_type = (routing.params.get("connector_type") if routing else None) or "rest_api"
    proposed_action = (pending.output or {}).get("proposed_action") or {}
    summary = proposed_action.get("summary", pending.call_id)
    connector = get_tool_registry().connectors.get(connector_type)
    ctx = ConnectorContext(
        tenant_id=state["tenant_id"],
        connection_id=(routing.params.get("connection_id") if routing else None),
        user_bearer_token=state["user"].bearer_token,
    )

    started = time.monotonic()
    result = await connector.execute_mutation(proposed_action, ctx)
    duration_ms = int((time.monotonic() - started) * 1000)

    executed_call = ToolCall(
        call_id=pending.call_id,
        tool_name=pending.tool_name,
        agent=pending.agent,
        input=pending.input,
        output=result.model_dump(mode="json"),
        status="succeeded" if result.success else "failed",
        error=result.error,
        requires_approval=True,
        duration_ms=duration_ms,
    )
    artifacts = []
    if result.success and result.data:
        artifacts.append(
            ArtifactRef(
                artifact_id=str(uuid.uuid4()),
                type="table",
                spec={"columns": sorted({k for row in result.data for k in row.keys()}), "rows": result.data},
                created_by_agent=AgentName.DATA,
            )
        )

    return {
        "tool_calls": [executed_call],
        "artifacts": artifacts,
        "reasoning_trace": [
            ReasoningStep(
                step="governance",
                detail=(
                    f"Approved and executed: {summary} ({result.execution_ms}ms)."
                    if result.success
                    else f"Approved but execution failed: {result.error}"
                ),
                agent=AgentName.GOVERNANCE,
                confidence=1.0 if result.success else None,
            )
        ],
        "final_response": result.answer if result.success else f"The action failed: {result.error}",
        "error": None if result.success else result.error,
    }
