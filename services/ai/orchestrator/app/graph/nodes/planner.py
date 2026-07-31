"""
Replaces admin_chat's four overlapping regex classifiers (intent_classifier.py, intent_router.py,
domain_router.py, dhis2_intent_router.py — none building on the also-unused
shared/classification/classifier.py) with one LLM-based decomposition step. This is the single
place a user turn gets classified, platform-wide.

Phase B scope: AgentName.DATA and AgentName.RESEARCH have implemented nodes (see graph/build.py
and graph/nodes/capabilities.py); the plan the LLM proposes is validated against that reality and
downgraded to a single conversational step when it names an agent that doesn't exist yet — never
silently pretend an unimplemented agent ran.
"""

import json
import uuid

from app.core.graph_state import AgentName, ExecutionPlan, GraphState, PlanStep, ReasoningStep
from app.graph.nodes.capabilities import IMPLEMENTED_AGENTS  # noqa: F401 (re-exported for callers)
from app.providers.task_types import TaskType

_SYSTEM_PROMPT = """You are the planning module of a healthcare-intelligence assistant, but you \
must plan generically — do not assume the user's question is about health data specifically; \
the platform serves any domain a tenant has connected a data source for.

Given the user's message, decide which single step answers it best:
- "data": requires querying a connected structured data source (a SQL/analytics database, \
DHIS2, or similar) — numbers, records, aggregates.
- "research": requires searching connected documents/knowledge sources (policies, protocols, \
manuals, uploaded files) — explanations, guidance, "what does X say about Y".
- "none": general conversation needing neither — answer directly.

Respond with ONLY a JSON object, no prose, matching this shape:

{"agent": "data"|"research"|"none", "goal": "<one sentence describing what the step should \
answer, or the direct conversational reply if agent is 'none'>", "rationale": "<why>"}
"""


def _fallback_plan(user_text: str) -> ExecutionPlan:
    return ExecutionPlan(
        steps=[
            PlanStep(
                step_id=str(uuid.uuid4()),
                agent=AgentName.DATA,
                goal=user_text,
            )
        ],
        rationale="Fallback: planner LLM call failed or returned unparseable output; "
        "defaulting to a single data-query step rather than blocking the turn.",
    )


async def plan_node(state: GraphState) -> dict:
    turn = state["turn_input"]
    user_text = turn.text

    if turn.wants_action:
        # Explicit client signal, never LLM-classified — see TurnInput.wants_action's docstring
        # for why: nothing that ends up pausing the graph for human approval should hinge on an
        # ambiguous model guess. Skips the LLM call entirely.
        plan = ExecutionPlan(
            steps=[PlanStep(step_id=str(uuid.uuid4()), agent=AgentName.DATA, goal=user_text)],
            rationale="Explicit action request from client (TurnInput.wants_action).",
        )
        return {
            "plan": plan,
            "reasoning_trace": [
                ReasoningStep(step="planning", detail=plan.rationale, agent=AgentName.PLANNER, confidence=1.0)
            ],
        }

    # Deferred import: pulls in shared.llm (and its provider SDKs) only when a turn is actually
    # being planned, not at module load — keeps _fallback_plan and this module's control flow
    # unit-testable without the full LLM stack installed.
    from app.providers.model_router import get_model_router

    router = get_model_router()

    try:
        raw = await router.chat(
            [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": user_text},
            ],
            task=TaskType.REASONING,
            temperature=0.0,
        )
        parsed = json.loads(raw)
        agent_choice = str(parsed["agent"])
        goal = str(parsed["goal"])
        rationale = str(parsed.get("rationale", ""))
    except Exception as exc:  # noqa: BLE001 — any parse/LLM failure degrades to the fallback plan
        plan = _fallback_plan(user_text)
        return {
            "plan": plan,
            "reasoning_trace": [
                ReasoningStep(
                    step="planning",
                    detail=f"Planner LLM call/parse failed ({exc!r}); used fallback single-step plan.",
                    agent=AgentName.PLANNER,
                )
            ],
        }

    agent_by_choice = {"data": AgentName.DATA, "research": AgentName.RESEARCH}
    if agent_choice in agent_by_choice:
        plan = ExecutionPlan(
            steps=[PlanStep(step_id=str(uuid.uuid4()), agent=agent_by_choice[agent_choice], goal=goal)],
            rationale=rationale,
        )
        return {
            "plan": plan,
            "reasoning_trace": [
                ReasoningStep(step="planning", detail=rationale, agent=AgentName.PLANNER, confidence=1.0)
            ],
        }

    # "none" (or any unrecognized value) — the goal text IS the response. Modeled as a zero-step
    # plan so downstream nodes have one clear signal ("len(plan.steps) == 0") instead of a
    # special "conversation agent" that would just be an empty passthrough.
    plan = ExecutionPlan(steps=[], rationale=rationale)
    return {
        "plan": plan,
        "final_response": goal,
        "reasoning_trace": [
            ReasoningStep(step="planning", detail=rationale, agent=AgentName.PLANNER, confidence=1.0)
        ],
    }
