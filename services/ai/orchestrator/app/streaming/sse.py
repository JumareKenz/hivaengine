"""
Event multiplexing over one SSE stream per turn (blueprint 09-api-and-streaming.md §9.2) —
`reasoning_step`/`tool_call`/`artifact_update` are read directly off each LangGraph node's
partial state update (`graph.astream(..., stream_mode="updates")`), so the frontend's reasoning
panel can never drift from what actually happened; it's the same data, not a second summary.

`token` events are simulated: shared.llm.client has no streaming API (confirmed — generate()/
chat() are both plain async->str), so the final response is chunked client-side after the graph
run completes rather than token-streamed live from a provider. See
app/providers/model_router.py's module docstring for why this isn't hand-rolled around the
shared client instead of fixed at the source.

A turn can end one of two ways: it completes (the loop below runs out, `graph.aget_state`
afterward has `.next == ()`), or it genuinely pauses on a `interrupt()` call inside
governance_gate.py — `stream_mode="updates"` surfaces that as a `{"__interrupt__": (...)}` chunk
(confirmed empirically against a real compiled graph, not assumed from docs). `run_turn_stream`
stops at that point instead of fake-completing the turn; `run_resume_stream` is the client's
second call, driving the SAME thread_id forward with a human's decision via `Command(resume=...)`.
"""

import json
import re
from collections.abc import AsyncIterator
from typing import Any

from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from app.core.graph_state import GraphState

_WORD_CHUNK = re.compile(r"\S+\s*")


def format_sse_event(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def _chunk_text(text: str) -> list[str]:
    if not text:
        return []
    return _WORD_CHUNK.findall(text)


def _events_for_update(node_name: str, partial: dict) -> list[str]:
    events = []
    for step in partial.get("reasoning_trace") or []:
        events.append(
            format_sse_event(
                "reasoning_step",
                {
                    "node": node_name,
                    "step": step.step,
                    "detail": step.detail,
                    "confidence": step.confidence,
                    "agent": step.agent.value if step.agent else None,
                },
            )
        )
    for call in partial.get("tool_calls") or []:
        events.append(
            format_sse_event(
                "tool_call",
                {
                    "call_id": call.call_id,
                    "tool": call.tool_name,
                    "status": call.status,
                    "duration_ms": call.duration_ms,
                },
            )
        )
    for artifact in partial.get("artifacts") or []:
        events.append(
            format_sse_event(
                "artifact_update",
                {
                    "artifact_id": artifact.artifact_id,
                    "type": artifact.type,
                    "version": artifact.version,
                    "spec": artifact.spec,
                },
            )
        )
    approval = partial.get("approval")
    if approval is not None:
        events.append(
            format_sse_event(
                "approval_required",
                {
                    "approval_id": approval.approval_id,
                    "risk_score": approval.risk_score,
                    "reasons": approval.reasons,
                },
            )
        )
    return events


async def run_turn_stream(
    graph: CompiledStateGraph,
    initial_state: GraphState,
    thread_id: str,
) -> AsyncIterator[str]:
    config = {"configurable": {"thread_id": thread_id}}
    paused = False

    async for update in graph.astream(initial_state, config=config, stream_mode="updates"):
        if "__interrupt__" in update:
            paused = True
            interrupt_obj = update["__interrupt__"][0]
            yield format_sse_event(
                "paused_for_approval",
                {"thread_id": thread_id, "interrupt_id": interrupt_obj.id, **interrupt_obj.value},
            )
            break
        for node_name, partial in update.items():
            if not partial:
                continue
            for event in _events_for_update(node_name, partial):
                yield event

    if paused:
        # Do NOT fake-stream a final_response or emit "done" — this turn isn't finished. The
        # client resumes it via POST .../messages/{thread_id}/approval, which drives
        # run_resume_stream below.
        return

    final_state = await graph.aget_state(config)
    response_text = (final_state.values or {}).get("final_response") or ""
    for chunk in _chunk_text(response_text):
        yield format_sse_event("token", {"delta": chunk})

    yield format_sse_event("done", {"thread_id": thread_id})


async def run_resume_stream(
    graph: CompiledStateGraph,
    resume_value: Any,
    thread_id: str,
) -> AsyncIterator[str]:
    """The approval endpoint's counterpart to run_turn_stream — drives a paused thread to
    completion with a human's decision. Never pauses again in this build (governance_gate.py's
    resume path always returns, either executing or rejecting), so no interrupt-detection loop
    is needed here — if that assumption stops holding once a second approval-gated step exists,
    this will need the same `__interrupt__` handling run_turn_stream has."""
    config = {"configurable": {"thread_id": thread_id}}

    async for update in graph.astream(Command(resume=resume_value), config=config, stream_mode="updates"):
        for node_name, partial in update.items():
            if node_name == "__interrupt__" or not partial:
                continue
            for event in _events_for_update(node_name, partial):
                yield event

    final_state = await graph.aget_state(config)
    response_text = (final_state.values or {}).get("final_response") or ""
    for chunk in _chunk_text(response_text):
        yield format_sse_event("token", {"delta": chunk})

    yield format_sse_event("done", {"thread_id": thread_id})
