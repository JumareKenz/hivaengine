"""
Shared body for every "call query_data, report what came back" agent — Data (structured sources)
and Research (documents/knowledge sources) differ only in which AgentName they report as and
which connector_type they fall back to when the Router didn't set one. Everything else (tool
invocation, error handling, artifact building) is identical, so it lives here once rather than
being copy-pasted per agent.
"""

import time
import uuid

from app.core.graph_state import (
    AgentName,
    AgentOutput,
    ArtifactRef,
    GraphState,
    ReasoningStep,
    ToolCall,
)
from app.tools.registry import QueryDataOutput, ToolContext, get_tool_registry


def _table_artifact(agent_output_source: QueryDataOutput, created_by: AgentName) -> ArtifactRef | None:
    result = agent_output_source.result
    if not result.success or not result.data:
        return None
    return ArtifactRef(
        artifact_id=str(uuid.uuid4()),
        type="table",
        spec={
            "columns": sorted({key for row in result.data for key in row.keys()}),
            "rows": result.data,
            "source_connector": agent_output_source.connector_type,
        },
        created_by_agent=created_by,
    )


async def run_query_data_agent(
    state: GraphState, *, agent: AgentName, default_connector_type: str
) -> dict:
    plan = state["plan"]
    routing = state["routing_decision"]
    assert plan is not None and plan.steps, f"{agent.value}_agent_node reached with no plan step"
    step = plan.steps[0]

    tool_registry = get_tool_registry()
    tool = tool_registry.get("query_data")

    connector_type = (routing.params.get("connector_type") if routing else None) or default_connector_type
    connection_id = routing.params.get("connection_id") if routing else None

    ctx = ToolContext(
        tenant_id=state["tenant_id"],
        user=state["user"],
        connection_id=connection_id,
        connector_type=connector_type,
    )

    call_id = str(uuid.uuid4())
    started = time.monotonic()
    tool_call = ToolCall(
        call_id=call_id,
        tool_name=tool.name,
        agent=agent,
        input={"question": step.goal},
        status="running",
    )

    try:
        output: QueryDataOutput = await tool.call({"question": step.goal}, ctx)
        duration_ms = int((time.monotonic() - started) * 1000)
        tool_call.status = "succeeded" if output.result.success else "failed"
        tool_call.output = output.model_dump(mode="json")
        tool_call.duration_ms = duration_ms
        tool_call.error = output.result.error

        if output.result.success:
            agent_output = AgentOutput(
                agent=agent,
                summary=output.result.answer or "Query executed successfully.",
                evidence=[output.result.query_used] if output.result.query_used else [],
                sources=[output.result.source],
                confidence=output.result.confidence,
                artifacts=[a for a in [_table_artifact(output, agent)] if a is not None],
            )
            reasoning = ReasoningStep(
                step="tool_execution",
                detail=(
                    f"query_data via {output.connector_type} returned "
                    f"{output.result.row_count} row(s) in {duration_ms}ms."
                ),
                agent=agent,
                confidence=output.result.confidence,
            )
            return {
                "agent_outputs": {agent.value: agent_output},
                "tool_calls": [tool_call],
                "artifacts": agent_output.artifacts,
                "reasoning_trace": [reasoning],
                "final_response": agent_output.summary,
            }
        else:
            error_msg = output.result.error or "The query failed with no error detail."
            return {
                "tool_calls": [tool_call],
                "reasoning_trace": [
                    ReasoningStep(
                        step="tool_execution",
                        detail=f"query_data via {output.connector_type} failed: {error_msg}",
                        agent=agent,
                    )
                ],
                "final_response": (
                    "I wasn't able to answer that from the connected data source: " + error_msg
                ),
                "error": error_msg,
            }
    except Exception as exc:  # noqa: BLE001 — a tool failure must not crash the graph run
        duration_ms = int((time.monotonic() - started) * 1000)
        tool_call.status = "failed"
        tool_call.duration_ms = duration_ms
        tool_call.error = str(exc)
        return {
            "tool_calls": [tool_call],
            "reasoning_trace": [
                ReasoningStep(
                    step="tool_execution",
                    detail=f"query_data raised an unhandled exception: {exc!r}",
                    agent=agent,
                )
            ],
            "final_response": "Something went wrong reaching the connected data source.",
            "error": str(exc),
        }
