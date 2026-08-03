"""
Proves the Router does NOT text-sniff for domain keywords — it only ever trusts an explicit
client-supplied hint or falls back to the domain-agnostic default. This is the regression test
for the specific anti-pattern the blueprint calls out (admin_chat's four regex classifiers).
"""

from app.core.graph_state import AgentName, ExecutionPlan, PlanStep, TurnInput, UserContext
from app.graph.nodes.router import route_node


def _state_with_text(text: str, connector_hint: str | None = None):
    return {
        "conversation_id": "c1",
        "tenant_id": "t1",
        "user": UserContext(user_id="u1", tenant_id="t1"),
        "turn_input": TurnInput(text=text, connector_hint=connector_hint),
        "plan": ExecutionPlan(
            steps=[PlanStep(step_id="s1", agent=AgentName.DATA, goal=text)], rationale="r"
        ),
        "routing_decision": None,
    }


async def test_mentioning_dhis2_in_text_does_not_force_the_dhis2_connector():
    # A message that reads like a DHIS2 question must NOT be routed to the dhis2 connector
    # unless the client explicitly said so — otherwise this is just the old regex classifier
    # in a new location.
    state = _state_with_text("show me DHIS2 facility indicators for last quarter")

    update = await route_node(state)

    assert update["routing_decision"].params["connector_type"] == "universal_sql"


async def test_explicit_connector_hint_is_honored():
    state = _state_with_text("show me facility indicators", connector_hint="dhis2")

    update = await route_node(state)

    assert update["routing_decision"].params["connector_type"] == "dhis2"


async def test_research_agent_defaults_to_documents_connector():
    state = _state_with_text("what does the enrollment policy say about waiting periods?")
    state["plan"] = ExecutionPlan(
        steps=[PlanStep(step_id="s1", agent=AgentName.RESEARCH, goal=state["turn_input"].text)],
        rationale="r",
    )

    update = await route_node(state)

    assert update["routing_decision"].params["connector_type"] == "documents"


async def test_unimplemented_agent_degrades_honestly():
    state = _state_with_text("build a maternal mortality dashboard")
    state["plan"] = ExecutionPlan(
        steps=[PlanStep(step_id="s1", agent=AgentName.REPORTING, goal="x")], rationale="r"
    )

    update = await route_node(state)

    assert update["routing_decision"].agent == AgentName.REPORTING
    assert "no implemented node" in update["routing_decision"].reason


async def test_capability_step_needs_no_connector_resolution():
    """planner.py already resolved which capability/workflow and drafted its payload — router's
    only job for this step is to route, not bind a connector."""
    state = _state_with_text("assess this claim")
    state["plan"] = ExecutionPlan(
        steps=[
            PlanStep(
                step_id="s1", agent=AgentName.CAPABILITY, goal="assess this claim",
                input_overrides={"kind": "capability", "name": "claims.validate", "payload": {"claim_id": "C1"}},
            )
        ],
        rationale="r",
    )

    update = await route_node(state)

    assert update["routing_decision"].agent == AgentName.CAPABILITY
    assert update["routing_decision"].params == {}
