"""
Replaces admin_chat's four overlapping regex classifiers (intent_classifier.py, intent_router.py,
domain_router.py, dhis2_intent_router.py — none building on the also-unused
shared/classification/classifier.py) with one LLM-based decomposition step. This is the single
place a user turn gets classified, platform-wide.

The classification step is `select_capability_or_workflow` (`_capability_selection.py`) — a
selection over the real, registered Capability Registry and Composition Engine, not a hardcoded
3-way choice. `AgentName.DATA`/`AgentName.RESEARCH` still have implemented nodes (see
graph/build.py and graph/nodes/capabilities.py), but they're reached today only through
`_fallback_plan()` below — the "everything else broke" safety net — since `data.query`/
`research.query` are themselves registered capabilities the selector can pick directly.
"""

import uuid

from app.artifacts.context import recent_artifact_context
from app.core.graph_state import AgentName, ExecutionPlan, GraphState, PlanStep, ReasoningStep
from app.graph.nodes._capability_context import capability_context_from_state
from app.graph.nodes._capability_selection import select_capability_or_workflow
from app.graph.nodes._conversation_history import recent_turns_context
from app.graph.nodes.capabilities import IMPLEMENTED_AGENTS  # noqa: F401 (re-exported for callers)
from app.memory.recall import recall_memories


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
            "plan_history": [plan.model_dump(mode="json")],
            "reasoning_trace": [
                ReasoningStep(step="planning", detail=plan.rationale, agent=AgentName.PLANNER, confidence=1.0)
            ],
        }

    ctx = capability_context_from_state(state)
    recalled_context = await recall_memories(
        tenant_id=ctx.tenant_id, user_id=ctx.user_id, query=user_text, workspace_id=state.get("workspace_id")
    )
    recent_artifact = await recent_artifact_context(
        state["conversation_id"], target_artifact_id=state.get("target_artifact_id")
    )
    recent_turns = await recent_turns_context(state["conversation_id"], current_user_text=user_text)
    selection = await select_capability_or_workflow(
        user_text, ctx, state.get("replan_context"),
        recalled_context=recalled_context, recent_artifact=recent_artifact, recent_turns=recent_turns,
    )
    llm_calls = [selection.llm_usage] if selection.llm_usage else []

    if selection.kind in ("capability", "workflow", "plan"):
        overrides: dict = {
            "kind": selection.kind,
            "name": selection.name,
            "payload": selection.payload,
            "edits_artifact_id": selection.edits_artifact_id,
            "connection_id": selection.connection_id,
        }
        if selection.kind == "plan":
            overrides["plan_definition"] = selection.plan_definition
        plan = ExecutionPlan(
            steps=[
                PlanStep(
                    step_id=str(uuid.uuid4()),
                    agent=AgentName.CAPABILITY,
                    goal=user_text,
                    input_overrides=overrides,
                )
            ],
            rationale=selection.rationale,
        )
        return {
            "plan": plan,
            "plan_history": [plan.model_dump(mode="json")],
            "llm_calls": llm_calls,
            "reasoning_trace": [
                ReasoningStep(step="planning", detail=selection.rationale, agent=AgentName.PLANNER, confidence=1.0)
            ],
        }

    if selection.direct_reply is not None:
        # The model genuinely decided nothing fits — its direct_reply IS the response. Modeled as
        # a zero-step plan so downstream nodes have one clear signal ("len(plan.steps) == 0")
        # instead of a special "conversation agent" that would just be an empty passthrough.
        plan = ExecutionPlan(steps=[], rationale=selection.rationale)
        return {
            "plan": plan,
            "plan_history": [plan.model_dump(mode="json")],
            "llm_calls": llm_calls,
            "final_response": selection.direct_reply,
            "reasoning_trace": [
                ReasoningStep(step="planning", detail=selection.rationale, agent=AgentName.PLANNER, confidence=1.0)
            ],
        }

    # direct_reply is None — the signal select_capability_or_workflow uses to mean the selection
    # call itself failed (LLM/parse/validation error), not a genuine "nothing fits" decision. One
    # true "everything broke, don't crash the turn" safety net, same as before this change.
    plan = _fallback_plan(user_text)
    return {
        "plan": plan,
        "plan_history": [plan.model_dump(mode="json")],
        "llm_calls": llm_calls,
        "reasoning_trace": [
            ReasoningStep(
                step="planning",
                detail=f"Capability selection failed ({selection.rationale}); used fallback single-step plan.",
                agent=AgentName.PLANNER,
            )
        ],
    }
