"""
Executes whatever `planner.py` selected via `select_capability_or_workflow` — a single capability,
a registered workflow, or an ad hoc multi-capability plan the selector composed on the fly (see
`_capability_selection.py`'s `_build_plan_selection`) — invoked through the same, unmodified
`CapabilityHost`/`Planner`/`ExecutionEngine` machinery `app/api/v2/capabilities.py`/
`app/api/v2/workflows.py` already use. A "workflow" and a "plan" only differ in where their
`WorkflowDefinition` comes from (the registry vs. the selector's own validated JSON) — everything
downstream (`Planner.plan()`, `ExecutionEngine.execute()`, `_format_workflow_result`) is identical.
This node adds no governance logic of its own: `HostCapabilityInvoker` routes every call through a
real, fully governed `CapabilityHost`, so authorization/lifecycle/audit are inherited automatically.

Never sets `requires_approval=True` on the `ToolCall` it produces — every candidate
`select_capability_or_workflow` can offer already has `requires_approval=False` (see
`_capability_selection.py`'s catalogue filter), so `governance_gate.py` needs no changes: its
`_pending_approval_call()` scan finds nothing pending for a turn that came through here and no-ops
through exactly as it does for a plain data/research turn today.
"""

import json
import logging
import time
import uuid
from typing import Any

from app.core.graph_state import AgentName, AgentOutput, GraphState, ReasoningStep, ToolCall
from app.fabric.adapters import HostCapabilityInvoker, PostgresLifecycleStore
from app.fabric.host import CapabilityHost
from app.fabric.registry import get_capability_registry
from app.fabric.workflows import get_workflow_registry
from app.graph.nodes._artifacts import (
    chart_artifact,
    dashboard_artifact,
    document_artifact,
    table_artifact,
    workflow_editor_artifact,
)
from app.graph.nodes._capability_context import capability_context_from_state
from app.providers.task_types import TaskType
from shared.fabric.adapters import NullEventPublisher
from shared.fabric.composition import (
    ExecutionEngine,
    Planner,
    WorkflowDefinition,
    WorkflowExecutionContext,
    WorkflowResult,
)
from shared.fabric.composition.errors import WorkflowError
from shared.fabric.contracts import (
    ApprovalRequired,
    CapabilityContext,
    CapabilityError,
    CapabilityRequest,
    CapabilityResult,
)

logger = logging.getLogger("hiva.graph.capability_agent")


def _build_artifacts(output: dict[str, Any], *, source: str, created_by: AgentName, payload: dict[str, Any] | None = None) -> list:
    """`payload` is the capability's real INPUT (e.g. reporting.render's RenderInput) — only ever
    available at the single-capability call site (`_format_capability_result`); a workflow/plan
    step has no single "the" payload the way a lone capability call does, so `_format_workflow_result`
    passes None and document artifacts it builds simply carry no source_* fields, same as before
    this param existed."""
    artifacts = []
    table = table_artifact(output.get("data"), source=source, created_by=created_by)
    if table is not None:
        artifacts.append(table)
    chart = chart_artifact(output.get("data"), source=source, created_by=created_by)
    if chart is not None:
        artifacts.append(chart)
    if output.get("content_base64") and output.get("filename"):
        payload = payload or {}
        artifacts.append(
            document_artifact(
                filename=output["filename"],
                content_base64=output["content_base64"],
                content_type=output.get("content_type"),
                created_by=created_by,
                source_title=payload.get("title"),
                source_columns=payload.get("columns"),
                source_data=payload.get("data"),
            )
        )
    return artifacts


async def _summarize(question: str, output: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """One LLM call, only reached when the result has no ready natural-language field. Reuses
    the same plain chat call every other node already uses — no new provider plumbing. Returns
    (summary, llm_usage) — llm_usage is None on the fallback-raw-dump path (no successful call to
    report), matching the "never fabricate" discipline every other trace field already follows."""
    from app.providers.model_router import get_model_router

    try:
        router = get_model_router()
        response = await router.chat_with_usage(
            [
                {
                    "role": "system",
                    "content": "Given a structured result from a healthcare-intelligence "
                    "capability, write a concise, plain-language answer to the user's question. "
                    "State only what the data actually shows — do not add caveats or "
                    "recommendations that aren't in the data.",
                },
                {
                    "role": "user",
                    "content": f"Question: {question}\n\nResult (JSON): {json.dumps(output, default=str)}",
                },
            ],
            task=TaskType.REASONING,
            temperature=0.0,
        )
        usage = response.usage
        llm_usage = {
            "purpose": "summarize", "provider": usage.provider, "model": usage.model,
            "prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens,
            "total_tokens": usage.total_tokens, "latency_ms": usage.latency_ms,
        }
        return response.content, llm_usage
    except Exception as exc:  # noqa: BLE001 — a summarization failure must not crash the turn
        logger.warning("Result summarization failed (%r); falling back to a raw dump.", exc)
        return f"Here's what came back: {json.dumps(output, default=str)}", None


def _stamp_parent(artifacts: list, edits_artifact_id: str | None) -> list:
    """Editable Artifacts — carries `PlanStep.input_overrides["edits_artifact_id"]` (the LLM's
    selection, untrusted until `_persist_turn_outcome` re-resolves it) onto every `ArtifactRef`
    this turn built, so persistence has something to check. A no-op (returns `artifacts` as-is)
    when nothing was selected as an edit target — exactly today's behavior."""
    if not edits_artifact_id:
        return artifacts
    return [a.model_copy(update={"parent_artifact_id": edits_artifact_id}) for a in artifacts]


def _capability_confidence(output: dict[str, Any]) -> float:
    raw = output.get("confidence_score", output.get("confidence"))
    return float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else 0.0


def _capability_sources(name: str, version: str, output: dict[str, Any]) -> list[str]:
    citations = output.get("citations")
    if isinstance(citations, list) and citations:
        return [c.get("filename", c.get("document_id", "?")) for c in citations if isinstance(c, dict)]
    return [f"{name}@{version}"]


async def _format_capability_result(
    name: str, payload: dict, result: CapabilityResult, *, question: str, call_id: str, started: float,
    edits_artifact_id: str | None = None,
) -> dict:
    duration_ms = int((time.monotonic() - started) * 1000)
    tool_call = ToolCall(
        call_id=call_id,
        tool_name=name,
        agent=AgentName.CAPABILITY,
        input=payload,
        output=result.model_dump(mode="json"),
        status="succeeded" if result.success else "failed",
        error=result.error.message if result.error else None,
        duration_ms=duration_ms,
    )

    if not result.success:
        error_msg = result.error.message if result.error else "unknown failure"
        return {
            "tool_calls": [tool_call],
            "reasoning_trace": [
                ReasoningStep(step="tool_execution", detail=f"{name} failed: {error_msg}", agent=AgentName.CAPABILITY)
            ],
            "final_response": f"I wasn't able to do that: {error_msg}",
            "error": error_msg,
        }

    output = result.output or {}
    answer = output.get("answer")
    if isinstance(answer, str) and answer:
        summary, llm_usage = answer, None
    else:
        summary, llm_usage = await _summarize(question, output)
    confidence = _capability_confidence(output)
    artifacts = _build_artifacts(output, source=name, created_by=AgentName.CAPABILITY, payload=payload)
    artifacts = _stamp_parent(artifacts, edits_artifact_id)
    recommended_actions = [json.dumps(output["ai_recommendation"], default=str)] if output.get("ai_recommendation") else []

    agent_output = AgentOutput(
        agent=AgentName.CAPABILITY,
        summary=summary,
        evidence=[result.correlation_id] if result.correlation_id else [],
        sources=_capability_sources(name, result.version, output),
        confidence=confidence,
        recommended_actions=recommended_actions,
        artifacts=artifacts,
    )
    return {
        "agent_outputs": {AgentName.CAPABILITY.value: agent_output},
        "tool_calls": [tool_call],
        "artifacts": artifacts,
        "llm_calls": [llm_usage] if llm_usage else [],
        "reasoning_trace": [
            ReasoningStep(
                step="tool_execution", detail=f"{name} succeeded in {duration_ms}ms.",
                agent=AgentName.CAPABILITY, confidence=confidence,
            )
        ],
        "final_response": summary,
        # Explicitly cleared, not omitted: on a replan round that succeeds after an earlier round
        # failed, state["error"] would otherwise stay stuck at the earlier failure's message
        # forever (a plain, non-reducer field — a missing key in this dict leaves it unchanged,
        # not cleared). Found while building app/graph/nodes/trace.py's success flag, which is
        # this field's first real reader.
        "error": None,
    }


async def _format_workflow_result(
    name: str, question: str, wf_result: WorkflowResult, definition: WorkflowDefinition, *, call_id: str, started: float,
    edits_artifact_id: str | None = None,
) -> dict:
    duration_ms = int((time.monotonic() - started) * 1000)
    tool_name = f"workflow:{name}"
    tool_call = ToolCall(
        call_id=call_id,
        tool_name=tool_name,
        agent=AgentName.CAPABILITY,
        input={},
        output=wf_result.model_dump(mode="json"),
        status="succeeded" if wf_result.success else "failed",
        error=wf_result.halt_message,
        duration_ms=duration_ms,
    )

    # Shows the graph that was actually run regardless of outcome — a workflow_editor is about
    # structure, not success, and definition is real either way.
    artifacts = [workflow_editor_artifact(definition, source=name, created_by=AgentName.CAPABILITY)]
    for step_id, step_output in wf_result.output.items():
        if isinstance(step_output, dict):
            artifacts.extend(_build_artifacts(step_output, source=f"{name}:{step_id}", created_by=AgentName.CAPABILITY))
    charts = [a for a in artifacts if a.type == "chart"]
    dashboard = dashboard_artifact(charts, source=name, created_by=AgentName.CAPABILITY)
    if dashboard is not None:
        artifacts.append(dashboard)
    artifacts = _stamp_parent(artifacts, edits_artifact_id)

    if not wf_result.success:
        message = wf_result.halt_message or "The workflow did not complete successfully."
        return {
            "tool_calls": [tool_call],
            "artifacts": artifacts,
            "reasoning_trace": [
                ReasoningStep(step="tool_execution", detail=f"{tool_name} halted: {message}", agent=AgentName.CAPABILITY)
            ],
            "final_response": f"I got partway through that but couldn't finish: {message}",
            "error": message,
        }

    summary, llm_usage = await _summarize(question, wf_result.output)
    confidences = [ev.confidence for ev in wf_result.evidence.values() if ev.confidence is not None]
    confidence = sum(confidences) / len(confidences) if confidences else 0.0
    sources = sorted({ev.capability for ev in wf_result.evidence.values() if not ev.skipped})
    evidence = [
        f"{step_id}: {ev.capability}@{ev.version}"
        for step_id, ev in sorted(wf_result.evidence.items())
        if not ev.skipped
    ]

    agent_output = AgentOutput(
        agent=AgentName.CAPABILITY,
        summary=summary,
        evidence=evidence,
        sources=sources,
        confidence=confidence,
        artifacts=artifacts,
    )
    return {
        "agent_outputs": {AgentName.CAPABILITY.value: agent_output},
        "tool_calls": [tool_call],
        "artifacts": artifacts,
        "llm_calls": [llm_usage] if llm_usage else [],
        "reasoning_trace": [
            ReasoningStep(
                step="tool_execution", detail=f"{tool_name} succeeded in {duration_ms}ms.",
                agent=AgentName.CAPABILITY, confidence=confidence,
            )
        ],
        "final_response": summary,
        "error": None,  # see _format_capability_result's success branch for why this is explicit
    }


def _failure(call_id: str, started: float, name: str, reply: str, error: str) -> dict:
    duration_ms = int((time.monotonic() - started) * 1000)
    return {
        "tool_calls": [
            ToolCall(
                call_id=call_id, tool_name=name or "unknown", agent=AgentName.CAPABILITY,
                input={}, status="failed", error=error, duration_ms=duration_ms,
            )
        ],
        "reasoning_trace": [
            ReasoningStep(step="tool_execution", detail=f"{name}: {error}", agent=AgentName.CAPABILITY)
        ],
        "final_response": reply,
        "error": error,
    }


async def capability_agent_node(state: GraphState) -> dict:
    plan = state["plan"]
    assert plan is not None and plan.steps, "capability_agent_node reached with no plan step"
    step = plan.steps[0]

    kind = step.input_overrides.get("kind")
    name = step.input_overrides.get("name")
    payload = step.input_overrides.get("payload", {})
    edits_artifact_id = step.input_overrides.get("edits_artifact_id")
    ctx: CapabilityContext = capability_context_from_state(state)

    call_id = str(uuid.uuid4())
    started = time.monotonic()

    try:
        if kind == "capability":
            result = await HostCapabilityInvoker().invoke(name, CapabilityRequest(payload=payload), ctx)
            return await _format_capability_result(
                name, payload, result, question=step.goal, call_id=call_id, started=started,
                edits_artifact_id=edits_artifact_id,
            )

        if kind in ("workflow", "plan"):
            # Same downstream sequence either way — a registered workflow and an ad hoc,
            # LLM-composed plan (app/graph/nodes/_capability_selection.py's _build_plan_selection)
            # differ only in where the WorkflowDefinition comes from.
            definition = (
                get_workflow_registry().resolve(name)
                if kind == "workflow"
                else WorkflowDefinition.model_validate(step.input_overrides["plan_definition"])
            )
            introspector = CapabilityHost(
                registry=get_capability_registry(), audit_sink=None,
                events=NullEventPublisher(), lifecycle=PostgresLifecycleStore(),
            )
            execution_plan = await Planner(introspector).plan(definition, ctx)
            wf_ctx = WorkflowExecutionContext.from_capability_context(ctx, variables=payload)
            wf_result = await ExecutionEngine(HostCapabilityInvoker()).execute(execution_plan, wf_ctx)
            return await _format_workflow_result(
                definition.name, step.goal, wf_result, definition, call_id=call_id, started=started,
                edits_artifact_id=edits_artifact_id,
            )

        return _failure(call_id, started, name or "unknown", "I don't have a way to do that yet.", "unrecognized selection kind")

    except ApprovalRequired as exc:
        # Defensive: not expected to fire given select_capability_or_workflow's catalogue filter
        # (only requires_approval=False capabilities/read_only workflows are ever offered).
        return _failure(
            call_id, started, name or "unknown",
            "That action needs human approval and can't run directly from a chat message yet.",
            str(exc),
        )
    except (CapabilityError, WorkflowError) as exc:
        return _failure(call_id, started, name or "unknown", f"I wasn't able to do that: {exc}", str(exc))
    except Exception as exc:  # noqa: BLE001 — a capability/workflow failure must not crash the turn
        logger.exception("capability_agent_node raised an unhandled exception invoking %r", name)
        return _failure(call_id, started, name or "unknown", "Something went wrong handling that.", str(exc))
