from app.core.graph_state import AgentName, ToolCall
from app.graph.nodes.governance_gate import governance_gate_node
from app.tools import registry as registry_module


async def test_read_only_tool_passes_through_without_approval():
    registry_module._tool_registry = None  # ensure default registry (query_data, requires_approval=False)

    state = {
        "tool_calls": [
            ToolCall(
                call_id="c1",
                tool_name="query_data",
                agent=AgentName.DATA,
                input={},
                status="succeeded",
            )
        ]
    }

    update = await governance_gate_node(state)

    assert "approval" not in update
    assert "not triggered" in update["reasoning_trace"][0].detail


async def test_no_tool_calls_is_a_no_op():
    update = await governance_gate_node({"tool_calls": []})
    assert "approval" not in update
    assert "not triggered" in update["reasoning_trace"][0].detail
