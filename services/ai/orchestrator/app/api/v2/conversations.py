"""
Blueprint 09-api-and-streaming.md §9.1, now backed by real Postgres persistence
(08-data-model-and-schema.md) instead of Phase A's bare in-memory UUID.

Important distinction, matching blueprint 04-knowledge-graph-and-memory.md §4.4's memory
layering: the LangGraph checkpoint thread is **per turn**, not per conversation. GraphState's
`tool_calls`/`reasoning_trace`/`artifacts` are reducer-annotated (operator.add) so LangGraph
appends to them across every `astream` call sharing one thread_id — reusing `conversation_id` as
the thread_id would silently accumulate every turn's tool calls into one ever-growing list for
the lifetime of the conversation. A fresh thread_id per turn keeps checkpointing scoped to
"resume this one turn if it's paused for approval," while durable cross-turn history lives where
it belongs: the `messages` table.
"""

import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import get_current_user
from app.core.database import get_db
from app.core.graph_state import GraphState, TurnInput, UserContext
from app.governance.audit import AuditRepository
from app.graph.build import get_orchestrator_graph
from app.memory.postgres_store import get_memory_store
from app.repositories.artifact_repo import ArtifactRepository
from app.repositories.conversation_repo import ConversationRepository
from app.repositories.tenant_repo import TenantRepository
from app.repositories.workspace_repo import WorkspaceRepository
from app.streaming.sse import run_resume_stream, run_turn_stream

logger = logging.getLogger("hiva.api.conversations")

router = APIRouter(prefix="/api/v2", tags=["conversations"])


class CreateConversationRequest(BaseModel):
    title: str | None = None
    workspace_id: str | None = None
    """Workspace Context (app/models/workspace.py) — explicit, non-inferred: this codebase never
    text-sniffs a message to decide something that changes what the planner sees
    (connector_hint/connection_id_hint's own precedent). Naming a workspace here is how a
    conversation joins it; there is no "continue working on X" name-matching."""


class CreateConversationResponse(BaseModel):
    conversation_id: str


class SendMessageRequest(BaseModel):
    text: str
    connector_hint: str | None = None
    connection_id_hint: str | None = None
    # Explicit action-request signal — see TurnInput.wants_action's docstring for why this is a
    # client-set flag, never inferred from `text` by the planner's LLM.
    action: bool = False
    target_artifact_id: str | None = None
    """Editable Artifacts (app/artifacts/context.py) — explicit, non-inferred: "edit THIS
    artifact" rather than "whatever I most recently produced in this conversation" (the default
    when omitted). Same precedent as workspace_id/connector_hint: never text-sniffed from `text`."""


class ApprovalRequest(BaseModel):
    approved: bool


class MessageOut(BaseModel):
    message_id: str
    role: str
    content: dict
    reasoning_trace: list | None = None
    execution_trace: dict | None = None
    created_at: str


class ConversationHistoryResponse(BaseModel):
    conversation_id: str
    messages: list[MessageOut]


@router.post("/conversations", response_model=CreateConversationResponse)
async def create_conversation(
    body: CreateConversationRequest = CreateConversationRequest(),
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CreateConversationResponse:
    tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(
        user.tenant_id, display_name=user.display_name
    )
    workspace_id: uuid.UUID | None = None
    if body.workspace_id is not None:
        workspace = await WorkspaceRepository(db).get(uuid.UUID(body.workspace_id))
        if workspace is None or workspace.tenant_id != tenant.tenant_id:
            raise HTTPException(status_code=404, detail="Workspace not found")
        workspace_id = workspace.workspace_id
    conversation = await ConversationRepository(db).create(
        tenant_id=tenant.tenant_id, user_id=user.user_id, title=body.title, workspace_id=workspace_id
    )
    await db.commit()
    return CreateConversationResponse(conversation_id=str(conversation.conversation_id))


@router.get("/conversations/{conversation_id}", response_model=ConversationHistoryResponse)
async def get_conversation_history(
    conversation_id: uuid.UUID,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ConversationHistoryResponse:
    tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(user.tenant_id)
    conv_repo = ConversationRepository(db)
    conversation = await conv_repo.get(conversation_id)
    if conversation is None or conversation.tenant_id != tenant.tenant_id:
        raise HTTPException(status_code=404, detail="Conversation not found")

    messages = await conv_repo.list_messages(conversation_id)
    return ConversationHistoryResponse(
        conversation_id=str(conversation_id),
        messages=[
            MessageOut(
                message_id=str(m.message_id),
                role=m.role,
                content=m.content,
                reasoning_trace=m.reasoning_trace,
                execution_trace=m.execution_trace,
                created_at=m.created_at.isoformat(),
            )
            for m in messages
        ],
    )


@router.post("/conversations/{conversation_id}/messages")
async def send_message(
    conversation_id: uuid.UUID,
    body: SendMessageRequest,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(
        user.tenant_id, display_name=user.display_name
    )
    conv_repo = ConversationRepository(db)
    conversation = await conv_repo.get(conversation_id)
    if conversation is None or conversation.tenant_id != tenant.tenant_id:
        raise HTTPException(status_code=404, detail="Conversation not found")

    artifact_repo = ArtifactRepository(db)
    if body.target_artifact_id is not None:
        target_artifact = await artifact_repo.get(uuid.UUID(body.target_artifact_id))
        if target_artifact is None or target_artifact.tenant_id != tenant.tenant_id:
            raise HTTPException(status_code=404, detail="Artifact not found")

    await conv_repo.add_message(conversation_id, role="user", content={"text": body.text})
    await db.commit()

    graph = get_orchestrator_graph()
    turn_id = str(uuid.uuid4())  # LangGraph checkpoint thread — one per turn, see module docstring
    initial_state: GraphState = {
        "conversation_id": str(conversation_id),
        "tenant_id": str(tenant.tenant_id),
        "user": user,
        "turn_input": TurnInput(
            text=body.text,
            connector_hint=body.connector_hint,
            connection_id_hint=body.connection_id_hint,
            wants_action=body.action,
        ),
        "intent": None,
        "plan": None,
        "routing_decision": None,
        "agent_outputs": {},
        "tool_calls": [],
        "artifacts": [],
        "reasoning_trace": [],
        "approval": None,
        "final_response": None,
        "error": None,
        "replan_count": 0,
        "replan_context": None,
        "replan_decision": None,
        "turn_started_at": datetime.now(timezone.utc),
        "plan_history": [],
        "observe_log": [],
        "llm_calls": [],
        "workspace_id": str(conversation.workspace_id) if conversation.workspace_id else None,
        "target_artifact_id": body.target_artifact_id,
    }

    audit_repo = AuditRepository(db)

    async def stream_and_persist():
        async for event in run_turn_stream(graph, initial_state, thread_id=turn_id):
            yield event

        config = {"configurable": {"thread_id": turn_id}}
        final_state = await graph.aget_state(config)
        values = final_state.values or {}

        if final_state.next:
            # Genuinely paused (governance_gate.py's interrupt()) — persist what happened so far
            # as a distinct "awaiting approval" message rather than pretending the turn finished.
            # The client resumes via POST .../messages/{turn_id}/approval.
            await _persist_turn_outcome(
                conv_repo=conv_repo,
                artifact_repo=artifact_repo,
                audit_repo=audit_repo,
                conversation_id=conversation_id,
                tenant_id=tenant.tenant_id,
                workspace_id=conversation.workspace_id,
                turn_id=turn_id,
                values=values,
                pending_approval=True,
            )
        else:
            await _persist_turn_outcome(
                conv_repo=conv_repo,
                artifact_repo=artifact_repo,
                audit_repo=audit_repo,
                conversation_id=conversation_id,
                tenant_id=tenant.tenant_id,
                workspace_id=conversation.workspace_id,
                turn_id=turn_id,
                values=values,
                pending_approval=False,
            )
        await db.commit()

    return StreamingResponse(
        stream_and_persist(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _persist_turn_outcome(
    *,
    conv_repo: ConversationRepository,
    artifact_repo: ArtifactRepository,
    audit_repo: AuditRepository,
    conversation_id: uuid.UUID,
    tenant_id: uuid.UUID,
    turn_id: str,
    values: dict,
    pending_approval: bool,
    workspace_id: uuid.UUID | None = None,
    tool_calls_override: list | None = None,
    reasoning_trace_override: list | None = None,
) -> None:
    """Shared by both the initial turn (send_message) and the approval resume — the only
    difference between them is WHICH slice of state["tool_calls"]/["reasoning_trace"] is new
    since the last time this turn was persisted. send_message always sees the full (first-time)
    list; the resume handler passes in only the delta (see its own comment for why that's a
    safe, provably-exact slice given this graph's shape, not a guess)."""
    tool_calls = tool_calls_override if tool_calls_override is not None else values.get("tool_calls", [])
    reasoning_trace = (
        reasoning_trace_override if reasoning_trace_override is not None else values.get("reasoning_trace", [])
    )

    if pending_approval:
        proposed = (tool_calls[-1].output or {}).get("proposed_action", {}) if tool_calls else {}
        response_text = proposed.get("summary") or "This action requires your approval before I can continue."
    else:
        response_text = values.get("final_response") or ""

    await conv_repo.add_message(
        conversation_id,
        role="assistant",
        content={"text": response_text, "turn_id": turn_id, "pending_approval": pending_approval},
        reasoning_trace=[step.model_dump(mode="json") for step in reasoning_trace],
        tool_calls=[call.model_dump(mode="json") for call in tool_calls],
        # None for a paused (pending_approval) outcome — the graph interrupted before ever
        # reaching trace_node, so there's genuinely nothing to report yet; the resume call gets
        # its own real trace once the turn actually completes.
        execution_trace=values.get("execution_trace"),
    )
    artifact_ids: list[str] = []
    for artifact in values.get("artifacts", []):
        # Editable Artifacts: `artifact.parent_artifact_id` (if set) is the LLM's own
        # `edits_artifact_id` selection — untrusted, same posture `_build_plan_selection`'s
        # capability-name handling already takes for a hallucinated/unauthorized reference. Only a
        # real, same-tenant artifact becomes real lineage; anything else is silently treated as "no
        # parent," never trusted outright.
        parent_id: uuid.UUID | None = None
        version = 1
        if artifact.parent_artifact_id:
            try:
                parent = await artifact_repo.get(uuid.UUID(artifact.parent_artifact_id))
            except ValueError:
                parent = None
            if parent is not None and parent.tenant_id == tenant_id:
                parent_id = parent.artifact_id
                version = parent.version + 1

        created = await artifact_repo.create(
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            workspace_id=workspace_id,
            type=artifact.type,
            spec=artifact.spec,
            created_by_agent=artifact.created_by_agent.value,
            parent_artifact_id=parent_id,
            version=version,
        )
        artifact_ids.append(str(created.artifact_id))

    # Memory Layer's one concrete auto-producer this increment ("previous analyses" — the exact
    # kind the user's own "continue yesterday's revenue analysis" example demonstrates). Only for
    # a turn that genuinely did something (>=1 capability invoked), never a plain chat reply, and
    # never for a paused-for-approval outcome (execution_trace doesn't exist yet at that point —
    # see the execution_trace=... comment above). A remember() failure must not break the turn:
    # this is a real, optional side effect, same posture as every other auxiliary write here.
    execution_trace = values.get("execution_trace") or {}
    user: UserContext | None = values.get("user")
    if not pending_approval and user is not None and execution_trace.get("capabilities_invoked", 0) >= 1:
        try:
            await get_memory_store().remember(
                tenant_id=user.tenant_id,
                user_id=user.user_id,
                kind="analysis",
                summary=response_text[:500],
                references={"conversation_id": str(conversation_id), "artifact_ids": artifact_ids},
                workspace_id=str(workspace_id) if workspace_id else None,
            )
        except Exception as exc:  # noqa: BLE001 — an optional memory write must not break the turn
            logger.warning("Failed to remember this turn's analysis (%r); continuing without it.", exc)

    # Governance's durable half (app/graph/nodes/governance_gate.py's interrupt() is the
    # in-graph, checkpointed half) — one hash-chained AuditEvent per tool call outcome, written
    # in the same transaction as the message/artifacts above.
    for call in tool_calls:
        await audit_repo.record(
            tenant_id=tenant_id,
            actor_type="agent",
            actor_id=call.agent.value,
            action=f"tool_call:{call.tool_name}",
            resource_type="tool_call",
            resource_id=call.call_id,
            details={
                "conversation_id": str(conversation_id),
                "turn_id": turn_id,
                "status": call.status,
                "duration_ms": call.duration_ms,
                "connector_type": (call.output or {}).get("connector_type"),
                "error": call.error,
            },
        )


@router.post("/conversations/{conversation_id}/messages/{turn_id}/approval")
async def respond_to_approval(
    conversation_id: uuid.UUID,
    turn_id: str,
    body: ApprovalRequest,
    user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    tenant = await TenantRepository(db).get_or_create_by_chatbot_platform_org_id(user.tenant_id)
    conv_repo = ConversationRepository(db)
    conversation = await conv_repo.get(conversation_id)
    if conversation is None or conversation.tenant_id != tenant.tenant_id:
        raise HTTPException(status_code=404, detail="Conversation not found")

    graph = get_orchestrator_graph()
    config = {"configurable": {"thread_id": turn_id}}
    state_before = await graph.aget_state(config)
    if not state_before.next:
        raise HTTPException(status_code=409, detail="No action is pending approval for this turn.")

    artifact_repo = ArtifactRepository(db)
    audit_repo = AuditRepository(db)
    # How many tool_calls/reasoning steps existed before this resume — governance_gate.py's
    # resume path adds exactly one of each (verified empirically, not assumed — see its
    # module docstring), so slicing from these counts is exact, not a heuristic.
    prior_tool_call_count = len(state_before.values.get("tool_calls", []))
    prior_reasoning_count = len(state_before.values.get("reasoning_trace", []))

    async def stream_and_persist():
        async for event in run_resume_stream(graph, {"approved": body.approved}, thread_id=turn_id):
            yield event

        final_state = await graph.aget_state(config)
        values = final_state.values or {}
        await _persist_turn_outcome(
            conv_repo=conv_repo,
            artifact_repo=artifact_repo,
            audit_repo=audit_repo,
            conversation_id=conversation_id,
            tenant_id=tenant.tenant_id,
            workspace_id=conversation.workspace_id,
            turn_id=turn_id,
            values=values,
            pending_approval=False,
            tool_calls_override=values.get("tool_calls", [])[prior_tool_call_count:],
            reasoning_trace_override=values.get("reasoning_trace", [])[prior_reasoning_count:],
        )
        await db.commit()

    return StreamingResponse(
        stream_and_persist(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
