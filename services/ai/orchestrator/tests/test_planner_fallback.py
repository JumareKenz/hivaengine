from app.core.graph_state import AgentName
from app.graph.nodes.planner import _fallback_plan


def test_fallback_plan_defaults_to_a_single_data_step():
    plan = _fallback_plan("how many facilities reported this month?")

    assert len(plan.steps) == 1
    assert plan.steps[0].agent == AgentName.DATA
    assert plan.steps[0].goal == "how many facilities reported this month?"
