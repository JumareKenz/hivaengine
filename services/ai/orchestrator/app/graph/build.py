"""
Assembles the LangGraph execution graph (blueprint 03-agent-orchestration.md §3.1).

    START -> planner -> [router -> capability_agent -> governance_gate -> trace -> END]
                                    (the primary path — planner selected a registered capability,
                                     workflow, or ad hoc plan from the live Capability Registry/
                                     Composition Engine; see app/graph/nodes/_capability_selection.py.
                                     On failure, loops through observe (app/graph/nodes/observe.py)
                                     back to planner instead of governance_gate — up to
                                     MAX_REPLAN_ROUNDS times — which either retries with a
                                     different selection, asks the user for what's missing via
                                     final_response, or accepts the honest failure. Never invoked
                                     on success: zero added cost on the normal path.)
                      -> [router -> data_agent       -> governance_gate -> trace -> END]
                      -> [router -> research_agent    -> governance_gate -> trace -> END]
                                    (reached only via planner.py's _fallback_plan() — the
                                     "capability selection itself failed" safety net, independent
                                     of the capability/workflow registries being healthy)
                      -> [router -> action_agent      -> governance_gate -> trace -> END]
                                    (TurnInput.wants_action — real human approval via governance
                                     gate's interrupt(), untouched by any of the above)
                      -> [governance_gate -> trace -> END]   (planner answered directly, no
                                     capability needed — still routed through governance_gate/trace,
                                     not a special-cased shortcut, so it leaves a trace too)
                         [router -> unimplemented_agent -> governance_gate -> trace -> END]
                                    (plan named an agent with no node yet — degrades honestly
                                     instead of crashing or silently no-op'ing)

Every path converges on `governance_gate` then `trace` (app/graph/nodes/trace.py) — one structured
`execution_trace` per completed turn (goal, plan history, every tool call, observe decisions,
token/latency usage), persisted alongside the assistant message by conversations.py. Pure state
summarization, no I/O, negligible cost.

Adding KG/Clinical/Reporting/Developer agents in later phases (if a genuinely different execution
shape is ever needed, not just a different domain — see PHASE4 alignment notes) means: write the
node, add it to app/graph/nodes/capabilities.py's IMPLEMENTED_AGENTS, add one
`graph.add_node(...)` + one entry in `_AGENT_NODE_BY_VALUE`. Planner, Router, and GovernanceGate
do not change.
"""

import inspect
from enum import Enum

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from pydantic import BaseModel

from app.core import graph_state as graph_state_module
from app.core.graph_state import GraphState


def _msgpack_allowlist_for(module) -> list[tuple[str, str]]:
    """(module, class_name) pairs for every Pydantic model / Enum GraphState is built from —
    LangGraph's checkpoint serializer requires custom types allow-listed explicitly (confirmed
    by running the graph: the implicit `True` fallback only warns, doesn't allow-list, and a
    hand-picked list silently goes stale the next time a field is added to graph_state.py)."""
    allowed = []
    for name, obj in vars(module).items():
        if inspect.isclass(obj) and obj.__module__ == module.__name__:
            if issubclass(obj, BaseModel) or issubclass(obj, Enum):
                allowed.append((module.__name__, name))
    return allowed
from app.graph.nodes.action_agent import action_agent_node
from app.graph.nodes.capability_agent import capability_agent_node
from app.graph.nodes.data_agent import data_agent_node
from app.graph.nodes.governance_gate import governance_gate_node
from app.graph.nodes.observe import observe_node
from app.graph.nodes.planner import plan_node
from app.graph.nodes.research_agent import research_agent_node
from app.graph.nodes.router import route_node
from app.graph.nodes.trace import trace_node

MAX_REPLAN_ROUNDS = 2
"""Caps the observe/replan loop at 3 total capability_agent executions per turn (this many
retries + the original attempt) — a safety valve, not a target; most turns never touch it since
observe is only reached after a failure. See app/graph/nodes/observe.py."""


def _after_planning(state: GraphState) -> str:
    plan = state["plan"]
    if plan is None or not plan.steps:
        # Straight to governance_gate (a no-op here — no pending approval), then trace: a plain
        # conversational reply is still an execution the user asked to leave a trace of, not a
        # special case exempt from observability.
        return "governance_gate"
    return "router"


def _after_capability_execution(state: GraphState) -> str:
    """Straight to governance_gate on success (observe is never even invoked — zero added cost on
    the normal path). On failure, gives observe_node one look UNLESS the replan budget is already
    spent, in which case the turn ends on the last honest failure apology rather than looping."""
    calls = state.get("tool_calls") or []
    if not calls or calls[-1].status != "failed":
        return "governance_gate"
    if state.get("replan_count", 0) >= MAX_REPLAN_ROUNDS:
        return "governance_gate"
    return "observe"


def _after_observation(state: GraphState) -> str:
    return "planner" if state.get("replan_decision") == "replan" else "governance_gate"


_AGENT_NODE_BY_VALUE = {
    "data": "data_agent",
    "research": "research_agent",
    "capability": "capability_agent",
}


def _after_routing(state: GraphState) -> str:
    decision = state["routing_decision"]
    if decision is None:
        return END
    if decision.params.get("mode") == "action":
        return "action_agent"
    return _AGENT_NODE_BY_VALUE.get(decision.agent.value, "unimplemented_agent")


async def _unimplemented_agent_node(state: GraphState) -> dict:
    decision = state["routing_decision"]
    agent_name = decision.agent.value if decision else "unknown"
    return {
        "final_response": (
            f"The '{agent_name}' capability isn't wired up yet in this build — "
            "this build only implements data and research queries. Ask about your connected "
            "data source or documents instead."
        ),
    }


def build_graph(checkpointer: BaseCheckpointSaver) -> CompiledStateGraph:
    """`checkpointer` is created and owned by the caller (app/main.py's lifespan) because a real
    durable saver (AsyncPostgresSaver) is itself an async context manager tied to a live
    connection — this module has no business opening or closing that connection, only wiring
    whatever saver it's handed into the compiled graph.

    `checkpointer` must already be constructed with its msgpack allowlist set (see
    app/main.py's lifespan) — GraphState is built from our own Pydantic models (UserContext,
    ExecutionPlan, ToolCall, ...) which need explicit allow-listing, but `.with_allowlist(...)`
    turns out NOT to be the way to add that here: it's a no-op whenever the base serde's
    allowlist is already `True` (the default `AsyncPostgresSaver.from_conn_string()` gets when
    no `serde=` is passed) — confirmed by reading `_with_msgpack_allowlist`'s source, which
    short-circuits on `True`/`False` before ever looking at what you pass it. The only way to
    get the explicit list (and silence the "will be blocked in a future version" warning) is to
    construct the `JsonPlusSerializer` with it up front and hand that in at construction time.
    """
    graph = StateGraph(GraphState)

    graph.add_node("planner", plan_node)
    graph.add_node("router", route_node)
    graph.add_node("data_agent", data_agent_node)
    graph.add_node("research_agent", research_agent_node)
    graph.add_node("capability_agent", capability_agent_node)
    graph.add_node("observe", observe_node)
    graph.add_node("action_agent", action_agent_node)
    graph.add_node("unimplemented_agent", _unimplemented_agent_node)
    graph.add_node("governance_gate", governance_gate_node)
    graph.add_node("trace", trace_node)

    graph.add_edge(START, "planner")
    graph.add_conditional_edges(
        "planner", _after_planning, {"router": "router", "governance_gate": "governance_gate"}
    )
    graph.add_conditional_edges(
        "router",
        _after_routing,
        {
            "data_agent": "data_agent",
            "research_agent": "research_agent",
            "capability_agent": "capability_agent",
            "action_agent": "action_agent",
            "unimplemented_agent": "unimplemented_agent",
            END: END,
        },
    )
    graph.add_edge("data_agent", "governance_gate")
    graph.add_edge("research_agent", "governance_gate")
    graph.add_conditional_edges(
        "capability_agent",
        _after_capability_execution,
        {"governance_gate": "governance_gate", "observe": "observe"},
    )
    graph.add_conditional_edges(
        "observe",
        _after_observation,
        {"planner": "planner", "governance_gate": "governance_gate"},
    )
    graph.add_edge("action_agent", "governance_gate")
    graph.add_edge("unimplemented_agent", "governance_gate")
    graph.add_edge("governance_gate", "trace")
    graph.add_edge("trace", END)

    return graph.compile(checkpointer=checkpointer)


_compiled_graph: CompiledStateGraph | None = None


def set_orchestrator_graph(graph: CompiledStateGraph) -> None:
    """Called once from app/main.py's lifespan, after the checkpointer's connection is open."""
    global _compiled_graph
    _compiled_graph = graph


def get_orchestrator_graph() -> CompiledStateGraph:
    if _compiled_graph is None:
        raise RuntimeError(
            "Orchestrator graph accessed before startup finished — build_graph() must run "
            "inside app/main.py's lifespan before any request is served."
        )
    return _compiled_graph
