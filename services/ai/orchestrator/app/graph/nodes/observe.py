"""
Reached only when the last capability/workflow/plan round failed and the graph's replan budget
(build.py's MAX_REPLAN_ROUNDS, checked BEFORE this node is ever entered — never here) isn't
exhausted. One more prompt-embedded-JSON LLM call, same convention as
`_capability_selection.py`'s own, deciding what happens next: try something different
("replan" — loops back to `planner`), ask the user for what's missing ("ask_user" — this turn's
`final_response`, no different from any other conversational reply), or accept the honest failure
`capability_agent_node` already produced ("done").

Never reached on a successful round — build.py's conditional edge routes straight to
`governance_gate` instead, so this adds zero latency/cost on the normal path.

A future 4th decision, not implemented yet: "delegate" — hand the failure to a specialist agent
(e.g. a failed developer-oriented capability delegated to a research agent to find documentation)
rather than retrying the same selector or asking the user. Deliberately not built now: no
specialist agents exist in this codebase yet (see build.py's module docstring — adding one is
still a later-phase decision), so there is nothing to delegate TO. This is the natural place for
that outcome once one exists — noted here so the decision isn't lost, not implemented speculatively.
"""

import json
import logging

from app.core.graph_state import AgentName, GraphState, ReasoningStep
from app.fabric.registry import get_capability_registry
from app.graph.nodes._artifacts import connection_wizard_artifact
from app.providers.task_types import TaskType

logger = logging.getLogger("hiva.graph.observe")


def _connection_wizard_for_failure(tool_name: str):
    """An "ask_user" round is the concrete trigger for the Dynamic UI increment's
    connection_wizard artifact (architecture/05-frontend-and-dynamic-ui.md) — but only when the
    failed tool is a real, resolvable capability with a real `supported_connector_types` value
    (e.g. data.query_dhis2 -> "dhis2"). A workflow-shaped tool_name ("workflow:...") or an
    unresolvable one returns None rather than guessing a connector type — never fabricated."""
    try:
        descriptor = get_capability_registry().describe(tool_name)
    except Exception:  # noqa: BLE001 — not every failed tool_name is a real capability name
        return None
    if not descriptor.supported_connector_types:
        return None
    return connection_wizard_artifact(
        descriptor.supported_connector_types[0], source=tool_name, created_by=AgentName.PLANNER
    )

_SYSTEM_PROMPT = """You are the re-planning module of a healthcare-intelligence assistant. A tool \
just failed while trying to answer the user's goal. Decide what should happen next.

User's goal: {goal}
Tool that failed: {tool_name}
Error: {error}
This is attempt {round_number}.

Respond with ONLY a JSON object, no prose: {{"decision": "done"|"replan"|"ask_user", "note": "..."}}

- "replan": choose this ONLY if a genuinely different capability or workflow already available to \
this caller could plausibly succeed where this one failed (e.g. an alternative data source). \
"note" becomes context for the next attempt — one or two sentences describing what failed and \
what to try differently.
- "ask_user": choose this when the gap is something only the user can supply (a missing \
connection, a missing identifier, an ambiguous target) and no other available capability could \
substitute. "note" IS the exact clarifying question shown to the user — specific and \
conversational, never technical or a raw error dump.
- "done": neither of the above helps — accept the existing failure as the answer for this turn.
"""


async def observe_node(state: GraphState) -> dict:
    calls = state.get("tool_calls") or []
    failed = calls[-1]
    round_number = state.get("replan_count", 0) + 1
    goal = state["turn_input"].text

    decision = "done"
    note = ""
    llm_calls: list[dict] = []
    try:
        from app.providers.model_router import get_model_router  # deferred, matches planner.py

        router = get_model_router()
        response = await router.chat_with_usage(
            [
                {
                    "role": "system",
                    "content": _SYSTEM_PROMPT.format(
                        goal=goal, tool_name=failed.tool_name,
                        error=failed.error or "unknown failure", round_number=round_number,
                    ),
                },
                {"role": "user", "content": goal},
            ],
            task=TaskType.EXTRACTION,
            temperature=0.0,
        )
        usage = response.usage
        llm_calls = [{
            "purpose": "observe", "provider": usage.provider, "model": usage.model,
            "prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens,
            "total_tokens": usage.total_tokens, "latency_ms": usage.latency_ms,
        }]
        parsed = json.loads(response.content)
        parsed_decision = parsed.get("decision")
        if parsed_decision not in ("replan", "ask_user", "done"):
            raise ValueError(f"unrecognized decision {parsed_decision!r}")
        decision = parsed_decision
        note = str(parsed.get("note") or "")
    except Exception as exc:  # noqa: BLE001 — an LLM/parse failure must never crash or loop the turn
        logger.warning("observe_node failed (%r); accepting the existing failure.", exc)
        decision, note = "done", ""

    reasoning = [
        ReasoningStep(
            step="observation",
            detail=f"Round {round_number}: {decision}" + (f" — {note}" if note else ""),
            agent=AgentName.PLANNER,
        )
    ]
    observe_log = [{"round": round_number, "decision": decision, "note": note}]

    if decision == "replan":
        context = note or f"{failed.tool_name} failed: {failed.error}"
        return {
            "replan_decision": "replan",
            "replan_count": round_number,
            "replan_context": context,
            "reasoning_trace": reasoning,
            "observe_log": observe_log,
            "llm_calls": llm_calls,
        }
    if decision == "ask_user":
        wizard = _connection_wizard_for_failure(failed.tool_name)
        return {
            "replan_decision": "ask_user",
            "final_response": note or "I need a bit more information to help with that — could you clarify?",
            "reasoning_trace": reasoning,
            "observe_log": observe_log,
            "llm_calls": llm_calls,
            "artifacts": [wizard] if wizard is not None else [],
        }
    return {
        "replan_decision": "done",
        "reasoning_trace": reasoning,
        "observe_log": observe_log,
        "llm_calls": llm_calls,
    }
