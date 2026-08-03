"""
Picks bindings for the plan's current step — for Phase A that means: which connector answers a
data question. Deliberately does NOT text-sniff the message for domain keywords ("if 'DHIS2' in
text: ...") — that is exactly the pattern this design replaces (see planner.py's module
docstring on the four regex classifiers it retires). Instead it trusts an explicit hint the
frontend supplies when the user picked a data source, and otherwise falls back to the
domain-agnostic default connector — never guesses a sector from vocabulary.
"""

from app.core.graph_state import AgentName, GraphState, ReasoningStep, RoutingDecision
from app.graph.nodes.capabilities import IMPLEMENTED_AGENTS

# Each implemented agent's domain-agnostic default connector — Data queries structured sources,
# Research queries the documents/knowledge corpus. Never a text-sniffed guess (see module
# docstring); this only fires when the client supplies no explicit connector_hint.
_DEFAULT_CONNECTOR_BY_AGENT: dict[AgentName, str] = {
    AgentName.DATA: "universal_sql",
    AgentName.RESEARCH: "documents",
}


async def route_node(state: GraphState) -> dict:
    plan = state["plan"]
    if plan is None or not plan.steps:
        # Planner already produced a direct response (conversation, not a data question) —
        # nothing to route.
        return {}

    # Phase A executes only the first step — multi-step plans are accepted by the schema
    # (blueprint 03-agent-orchestration.md) but looping over steps is Phase B scope, once more
    # than one agent has a real node. Documented here rather than silently truncated elsewhere.
    step = plan.steps[0]

    if step.agent not in IMPLEMENTED_AGENTS:
        decision = RoutingDecision(
            agent=step.agent,
            reason=f"Agent {step.agent.value!r} has no implemented node in this build.",
        )
        return {
            "routing_decision": decision,
            "reasoning_trace": [
                ReasoningStep(
                    step="routing",
                    detail=decision.reason,
                    agent=step.agent,
                )
            ],
        }

    if step.agent == AgentName.CAPABILITY:
        # planner.py already resolved which capability/workflow and drafted its input
        # (step.input_overrides) — nothing left to bind here. connection_id, if any, is read
        # directly off turn_input by capability_agent_node itself, not via params.
        decision = RoutingDecision(
            agent=AgentName.CAPABILITY,
            params={},
            reason="Capability-selected step — no connector resolution needed.",
        )
        return {
            "routing_decision": decision,
            "reasoning_trace": [
                ReasoningStep(step="routing", detail=decision.reason, agent=step.agent, confidence=1.0)
            ],
        }

    turn = state["turn_input"]

    if turn.wants_action:
        # Explicit action request — routed to action_agent regardless of which mutation-capable
        # connector answers it. connector_hint picks which one (rest_api, reporting, ...),
        # defaulting to rest_api — same "explicit hint, else domain-agnostic default" rule as
        # every other turn, not a special case.
        action_connector = turn.connector_hint or "rest_api"
        decision = RoutingDecision(
            agent=step.agent,
            params={
                "connector_type": action_connector,
                "connection_id": turn.connection_id_hint,
                "mode": "action",
            },
            reason=f"Explicit action request from client — routing to action_agent ({action_connector}).",
        )
        return {
            "routing_decision": decision,
            "reasoning_trace": [
                ReasoningStep(step="routing", detail=decision.reason, agent=step.agent, confidence=1.0)
            ],
        }

    default_connector = _DEFAULT_CONNECTOR_BY_AGENT.get(step.agent, "universal_sql")
    connector_type = turn.connector_hint or default_connector
    decision = RoutingDecision(
        agent=step.agent,
        params={"connector_type": connector_type, "connection_id": turn.connection_id_hint},
        reason=(
            f"Explicit connector_hint={turn.connector_hint!r} from client"
            if turn.connector_hint
            else f"No connector hint supplied — using the domain-agnostic default ({default_connector})."
        ),
    )
    return {
        "routing_decision": decision,
        "reasoning_trace": [
            ReasoningStep(step="routing", detail=decision.reason, agent=step.agent, confidence=1.0)
        ],
    }
