"""
The object every LangGraph node reads and writes. Nothing in this module names a health-sector
concept — "domain" only ever appears as a free-text field resolved from a connector's schema at
runtime (see app/tools/connectors/base.py). A retailer's inventory system and a state's DHIS2
instance are both just "a connector with a schema" as far as this state shape is concerned.
"""

import operator
from datetime import datetime, timezone
from enum import Enum
from typing import Annotated, Any, TypedDict

from pydantic import BaseModel, Field


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AgentName(str, Enum):
    """The agent roster. Only DATA is implemented in Phase A — the rest are routable targets
    the Planner/Router already know how to name, wired up in later phases (see
    /root/Ecos/architecture/03-agent-orchestration.md). Adding an agent is adding an enum value
    + a graph node, never a change to GraphState itself."""

    PLANNER = "planner"
    ROUTER = "router"
    DATA = "data"
    RESEARCH = "research"
    CAPABILITY = "capability"
    KNOWLEDGE_GRAPH = "knowledge_graph"
    CLINICAL = "clinical"
    REPORTING = "reporting"
    WORKFLOW = "workflow"
    DEVELOPER = "developer"
    GOVERNANCE = "governance"


class UserContext(BaseModel):
    user_id: str
    tenant_id: str
    roles: list[str] = Field(default_factory=list)
    display_name: str | None = None
    # Forwarded to downstream services that authorize per-user rather than per-service
    # (e.g. admin_chat's org-member-gated routes) — see app/tools/internal/http_client.py.
    bearer_token: str | None = None


class TurnInput(BaseModel):
    text: str
    file_refs: list[str] = Field(default_factory=list)
    voice_transcript: str | None = None
    # Set by the frontend's data-source picker when the user has explicitly selected a
    # connection (blueprint 05-frontend-and-dynamic-ui.md's connection_wizard/sidebar Data
    # Sources view) — this is how the Router picks a connector without text-sniffing the
    # message for domain keywords, which would just reintroduce the regex-classifier problem
    # this design replaces (see graph/nodes/planner.py module docstring).
    connector_hint: str | None = None
    connection_id_hint: str | None = None
    # Explicit, client-set signal that this turn proposes a state-changing action (a REST
    # mutation) rather than asking a question — deliberately NOT inferred by the Planner's LLM
    # classification, for the same reason connector selection isn't text-sniffed: something that
    # pauses the graph for human approval must never be triggered by an ambiguous LLM guess.
    # See graph/nodes/planner.py's short-circuit and graph/nodes/action_agent.py.
    wants_action: bool = False


class Intent(BaseModel):
    category: str  # e.g. "data_query", "conversation", "connector_setup" — open vocabulary,
    # not a closed domain-specific enum; the Router assigns these from the request itself.
    confidence: float
    raw_classification_notes: str | None = None


class PlanStep(BaseModel):
    step_id: str
    agent: AgentName
    goal: str
    depends_on: list[str] = Field(default_factory=list)
    input_overrides: dict[str, Any] = Field(default_factory=dict)


class ExecutionPlan(BaseModel):
    steps: list[PlanStep]
    rationale: str


class ToolCall(BaseModel):
    call_id: str
    tool_name: str
    agent: AgentName
    input: dict[str, Any]
    output: dict[str, Any] | None = None
    # pending | running | succeeded | failed | pending_approval | rejected
    #
    # pending_approval/rejected exist for tools proposed but not yet (or never) executed — see
    # graph/nodes/action_agent.py + graph/nodes/governance_gate.py. A single logical action
    # produces TWO ToolCall entries sharing one call_id as the graph pauses and resumes: first
    # pending_approval (built, never executed), then succeeded/failed/rejected (the outcome after
    # a human decides). Both land in state["tool_calls"] via the operator.add reducer — that's
    # deliberate, not a bug: it's the real proposal-then-outcome audit trail, not a
    # single-mutable-record model.
    status: str = "pending"
    error: str | None = None
    requires_approval: bool = False
    started_at: datetime = Field(default_factory=_now)
    completed_at: datetime | None = None
    duration_ms: int | None = None


class ArtifactRef(BaseModel):
    artifact_id: str
    type: str  # matches UISpec.type in the frontend blueprint — table, chart, dashboard, ...
    version: int = 1
    spec: dict[str, Any]
    created_by_agent: AgentName
    parent_artifact_id: str | None = None
    """Editable Artifacts (app/artifacts/context.py) — set when this turn's artifact is an edited
    version of a prior one (from `PlanStep.input_overrides["edits_artifact_id"]`). `None` (the
    default, every call site before this field existed) means a fresh, unrelated artifact — exactly
    today's behavior. The real `version` bump/lineage row only happens at persistence time
    (app/api/v2/conversations.py's `_persist_turn_outcome`), which re-resolves this id defensively
    rather than trusting it — this field is just the carrier from graph node to that persistence
    step."""


class ReasoningStep(BaseModel):
    step: str  # short label: "routing", "tool_selection", "validation", ...
    detail: str
    confidence: float | None = None
    agent: AgentName | None = None
    at: datetime = Field(default_factory=_now)


class RoutingDecision(BaseModel):
    """What the Router decided for the plan's current step — e.g. which connector answers a
    data question. Kept generic: `params` carries agent-specific hints (a connector_type, a
    connection_id) without GraphState itself needing to know what any of them mean."""

    agent: AgentName
    params: dict[str, Any] = Field(default_factory=dict)
    reason: str


class ApprovalState(BaseModel):
    approval_id: str
    status: str  # pending | approved | rejected
    risk_score: float
    reasons: list[str]
    pending_action: dict[str, Any]


class AgentOutput(BaseModel):
    agent: AgentName
    summary: str
    evidence: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    confidence: float
    recommended_actions: list[str] = Field(default_factory=list)
    follow_ups: list[str] = Field(default_factory=list)
    artifacts: list[ArtifactRef] = Field(default_factory=list)


def _merge_dict(left: dict, right: dict) -> dict:
    merged = dict(left)
    merged.update(right)
    return merged


class GraphState(TypedDict):
    conversation_id: str
    tenant_id: str
    user: UserContext
    turn_input: TurnInput

    intent: Intent | None
    plan: ExecutionPlan | None
    routing_decision: RoutingDecision | None

    # Reducer-annotated fields accumulate across node visits instead of being overwritten —
    # required so parallel/sequential agent steps don't clobber each other's contributions.
    agent_outputs: Annotated[dict[str, AgentOutput], _merge_dict]
    tool_calls: Annotated[list[ToolCall], operator.add]
    artifacts: Annotated[list[ArtifactRef], operator.add]
    reasoning_trace: Annotated[list[ReasoningStep], operator.add]

    approval: ApprovalState | None
    final_response: str | None
    error: str | None

    # Re-planning loop (app/graph/nodes/observe.py) — plain fields, always read defensively via
    # `.get(...)` at every call site (never `state[...]`) so no pre-existing initial-state dict
    # anywhere (tests, conversations.py before this field existed) needs to supply them.
    replan_count: int
    """Rounds spent so far. Bumped only by observe_node; the graph's conditional edge after
    capability_agent is what enforces the MAX_REPLAN_ROUNDS budget, not this field itself."""
    replan_context: str | None
    """The note from the last "replan" decision — fed to the next plan_node round so it tries
    something different, not the same failing selection again."""
    replan_decision: str | None
    """Transient signal set by observe_node ("replan"|"ask_user"|"done") and read by the
    conditional edge right after it. Harmless leftover state once consumed, same as
    routing_decision already is between turns."""

    # Planner observability (app/graph/nodes/trace.py) — same defensive-`.get(...)`-everywhere
    # discipline as the replan fields above; no existing initial-state dict needs updating.
    turn_started_at: datetime | None
    """Set once, in conversations.py's initial_state — real wall-clock total-turn latency at
    trace time, not a sum of component latencies (which would undercount scheduling/DB time)."""
    plan_history: Annotated[list[dict], operator.add]
    """Every round's plan (plan_node's own plan.model_dump()), appended alongside `plan`'s
    plain overwrite — `plan` stays the router's single source of truth; this is the durable
    round-by-round record for the trace. First entry is the turn's initial plan."""
    observe_log: Annotated[list[dict], operator.add]
    """Every round's observe_node decision ({"round","decision","note"}), appended alongside
    replan_decision/replan_context's plain overwrite — same relationship as plan/plan_history."""
    llm_calls: Annotated[list[dict], operator.add]
    """One entry per LLM call this turn made (selection/observe/summarize), each carrying real
    provider/model/token counts/latency from shared.llm.client.LLMUsage — never fabricated."""
    execution_trace: dict | None
    """Set once, by app/graph/nodes/trace.py, after governance_gate — the structured summary of
    everything this turn did. Not written to the DB by the node itself; conversations.py persists
    it alongside the assistant message, same as every other GraphState field."""

    workspace_id: str | None
    """Workspace Context (app/models/workspace.py) — the conversation's real workspace_id, set
    once in conversations.py's initial_state from the conversation's own DB row. `None` means this
    conversation isn't in any workspace (the default) — same defensive-`.get(...)`-everywhere
    discipline as every other field added this session."""

    target_artifact_id: str | None
    """Editable Artifacts (app/artifacts/context.py) — explicit, non-inferred override from
    `SendMessageRequest.target_artifact_id` (same precedent as `workspace_id`/`connector_hint`):
    "edit THIS specific artifact" rather than "whatever I most recently produced in this
    conversation" (the default `recent_artifact_context` falls back to when this is `None`)."""
