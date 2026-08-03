"""
Capability/workflow selection — the piece that lets `planner.py` decide "what should answer this
turn" from the platform's real, registered catalogue instead of a hardcoded 3-way choice.

Same convention `planner.py`'s old inline classifier and `app/tools/connectors/rest_api.py`'s
`_PLAN_SYSTEM_PROMPT` already use: embed the candidate list as JSON in a system prompt, ask for
one JSON object back, `json.loads()` with a safe fallback. No native LLM function-calling exists
anywhere in this codebase (confirmed by grep across every provider path) — introducing it would be
new provider plumbing, not a routing change, so this reuses the existing convention.

Only `requires_approval=False` capabilities and `read_only=True` workflows are ever offered as
candidates. `requires_approval` is the actual safety boundary: `CapabilityHost.invoke()` only ever
raises `ApprovalRequired` when `descriptor.permissions.requires_approval` is `True` — `mutating` is
never read by `invoke()` at all. Filtering `mutating=True` capabilities out too is policy, not the
safety guarantee: don't offer a state-changing action through a read-oriented conversational
selector even if it happens to be auto-approvable. Every capability registered today satisfies
both filters, so this is forward-looking, not a current restriction.
"""

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.graph_state import GraphState  # noqa: F401  (referenced in docstrings/typing below)
from app.fabric.adapters import PostgresLifecycleStore
from app.fabric.host import CapabilityHost, effective_roles
from app.fabric.registry import get_capability_registry
from app.fabric.workflows import get_workflow_registry
from app.providers.task_types import TaskType
from shared.fabric.adapters import NullEventPublisher
from shared.fabric.composition import WorkflowDefinition, WorkflowGraph, WorkflowStep
from shared.fabric.composition.workflow import VAR_PREFIX
from shared.fabric.contracts import CapabilityContext, CapabilityDescriptor

logger = logging.getLogger("hiva.graph.capability_selection")

_MAX_PLAN_STEPS = 8
"""Runaway-plan guard on an LLM-authored ad hoc task graph — registered workflows have no such
cap (a human author already made that call), but nothing bounds an ad hoc one otherwise."""

_SYSTEM_PROMPT = """You are the capability-selection module of a healthcare-intelligence \
assistant, but you must select generically — do not assume the user's question is about health \
data specifically; the platform serves any domain a tenant has connected a data source for.

Given the user's message, choose the single best way to answer it from what is actually \
available to this caller right now: one capability, one pre-built workflow, an ad hoc plan you \
compose from multiple capabilities, or nothing (a plain conversational reply).

Current date/time (UTC): {current_datetime}. Use this to resolve relative time language in the \
user's message ("today", "this week", "since yesterday") into a real ISO 8601 timestamp when a \
capability or workflow variable calls for one — never guess a date from training data.

Available capabilities (JSON): {capabilities}

Available workflows (JSON): {workflows}

Prefer "capability" or "workflow" whenever ONE of them alone answers the request — they're \
cheaper and already validated. Use "plan" ONLY when the goal genuinely needs two or more of the \
capabilities above chained together (e.g. "detect anomalies on this claim and give me a report" \
needs an anomaly-detection capability THEN a reporting capability — no single capability does \
both).

A plan is a small task graph: a list of steps, each `{{"id", "capability", "input", \
"depends_on"}}`. `id` is a short lowercase identifier unique within the plan. `capability` must \
be an exact name from the capabilities list above. `input` is that capability's argument object, \
where any value may be a placeholder instead of a literal:
  - "$var.name" — a value supplied in "payload" below (e.g. a claim id pulled from the user's \
message).
  - "$steps.step_id.field" — a value read from an earlier step's own output by field name (or \
"$steps.step_id" for that step's whole output). The referenced step_id MUST also appear in this \
step's "depends_on" list.
Example plan for "find anomalies on claim C1 and give me a CSV report of them":
{{"kind": "plan", "steps": [
  {{"id": "detect", "capability": "claims.anomaly", "input": {{"claim_id": "$var.claim_id"}}, "depends_on": []}},
  {{"id": "report", "capability": "reporting.render", "input": {{"title": "Anomaly Report", \
"columns": ["remark_code", "variance_pct"], "data": "$steps.detect.anomalies", "format": "csv"}}, "depends_on": ["detect"]}}
], "payload": {{"claim_id": "C1"}}, "rationale": "...", "direct_reply": null}}

A step may ALSO carry an optional "for_each" — "$var.name" or "$steps.step_id[.field]" pointing \
at a JSON array — to run that SAME capability once per item in the array, instead of writing one \
step per item (use this whenever the user names or implies MULTIPLE items for the same check — \
"these 3 claims", "every claim you just found"). Inside a "for_each" step's own "input", "$item" \
is the current item as a whole and "$item.field" is one of its fields — these two placeholders are \
ONLY valid inside that step. A step AFTER a "for_each" step reads the whole fan-out result via \
"$steps.step_id.items" (a list of one {{"item", "output", "error"}} row per input item) — never a \
bare "$steps.step_id" for a for_each step.
Example plan for "check anomalies on claims C1, C2, and C3, give me one combined report":
{{"kind": "plan", "steps": [
  {{"id": "detect", "capability": "claims.anomaly", "for_each": "$var.claim_ids", \
"input": {{"claim_id": "$item"}}, "depends_on": []}},
  {{"id": "report", "capability": "reporting.render", "input": {{"title": "Anomaly Report", \
"columns": ["item", "output", "error"], "data": "$steps.detect.items", "format": "csv"}}, "depends_on": ["detect"]}}
], "payload": {{"claim_ids": ["C1", "C2", "C3"]}}, "rationale": "...", "direct_reply": null}}

"reporting.render"'s "data" argument MUST be a bare JSON array, never a whole step's object output. \
When an earlier step's output is an object that CONTAINS the list you want (e.g. \
{{"events": [...], "count": 100}}), you MUST reference that named field directly — \
"$steps.step_id.events", never the bare "$steps.step_id" — exactly like a for_each step's own \
".items" field above. Passing a step's whole dict output as "data" will fail validation.

If the user asks you to remember, save, or note a preference/instruction for future turns, and \
none of the capabilities or workflows listed above actually persists it (there is no general \
user-preference-storage capability today), you MUST NOT reply as though you saved it — that is a \
false promise the platform cannot keep, and a later conversation will genuinely have no memory of \
it. Be honest instead: acknowledge the request but say plainly that you don't have a way to save \
preferences across conversations right now, in a "none" (direct_reply) response.

Respond with ONLY a JSON object, no prose, matching this shape:

{{"kind": "capability"|"workflow"|"plan"|"none", \
"name": "<exact name from one of the lists above, or null if kind is 'workflow'/'plan'/'none'>", \
"steps": [<only present if kind is 'plan' — see the plan shape above; omit or empty otherwise>], \
"payload": {{<arguments for the chosen capability's input fields, the chosen workflow's listed \
variables, or the plan's "$var." bindings, as key/value pairs — empty object if kind is 'none'>}}, \
"edits_artifact_id": "<the artifact_id from 'The artifact currently in view' below, ONLY if this \
message is clearly an edit/follow-up on it (e.g. 'turn this into slides', 'add another chart', \
'compare with last month'); otherwise null>", \
"rationale": "<why>", \
"direct_reply": "<a direct conversational answer, only if kind is 'none'; otherwise null>"}}
"""


class Selection(BaseModel):
    kind: Literal["capability", "workflow", "plan", "none"]
    name: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    plan_definition: dict[str, Any] | None = Field(
        default=None,
        description="Only set for kind='plan' — a pre-validated WorkflowDefinition.model_dump(), "
        "built by _build_plan_selection AFTER the LLM's raw step list is validated. Never taken "
        "directly from the LLM's own JSON output.",
    )
    rationale: str = ""
    direct_reply: str | None = None
    edits_artifact_id: str | None = Field(
        default=None,
        description="Editable Artifacts — set only when the LLM judged this message a follow-up "
        "edit on 'The artifact currently in view' (recent_artifact). Untrusted, LLM-supplied: "
        "resolved defensively (existence + tenant ownership re-checked) at persistence time in "
        "app/api/v2/conversations.py, never trusted outright, same posture as a hallucinated "
        "capability name in an ad hoc plan.",
    )
    llm_usage: dict[str, Any] | None = Field(
        default=None,
        description="Real token/latency numbers for the selection call that produced this "
        "Selection (app/core/graph_state.py's llm_calls trace) — set once, after the call "
        "succeeds, in select_capability_or_workflow itself. Same carrier-field precedent as "
        "plan_definition above; not part of what the LLM is asked to produce.",
    )


def _capability_candidate(descriptor: CapabilityDescriptor) -> dict[str, Any]:
    """Deliberately flat, not the full JSON Schema — just enough for the model to choose between
    candidates and draft arguments, matching `rest_api.py`'s own established "just enough to have
    something to choose between" convention rather than bloating the prompt with a full contract."""
    schema = descriptor.input_schema
    required = set(schema.get("required", []))
    fields = [
        f"{name}{' (required)' if name in required else ''}: {info.get('type', 'any')}"
        for name, info in schema.get("properties", {}).items()
    ]
    return {
        "kind": "capability",
        "name": descriptor.name,
        "title": descriptor.title,
        "description": descriptor.description,
        "fields": fields,
    }


def _declared_variables(definition: WorkflowDefinition) -> list[str]:
    """A workflow has no single input schema — its `$var.name` placeholders are scattered inside
    each step's `input` template (see `workflow.py`'s module docstring). Recursively collects
    every referenced variable name so the model has something concrete to fill in."""
    found: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, str) and value.startswith(VAR_PREFIX):
            found.add(value[len(VAR_PREFIX):])
        elif isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)

    for step in definition.steps:
        walk(step.input)
    return sorted(found)


def _workflow_candidate(definition: WorkflowDefinition) -> dict[str, Any]:
    return {
        "kind": "workflow",
        "name": definition.name,
        "title": definition.title,
        "description": definition.description,
        "variables": _declared_variables(definition),
    }


def _workflow_is_visible(definition: WorkflowDefinition, roles: list[str]) -> bool:
    """Advisory/UX filter only — matches `CapabilityRegistry`'s `is_authorized()` shape, but does
    NOT replace real authorization: `Planner.plan()` (called by `capability_agent_node` before
    anything executes) re-checks per-step roles via `describe()` and fails cleanly
    (`WorkflowValidationFailed`) if this pre-filter got it wrong. `required_permissions` is the
    *union* of what a workflow's steps need, so this can both under- and over-include relative to
    any one step — acceptable exactly because `Planner.plan()` stays authoritative."""
    if not definition.required_permissions:
        return True
    return bool(effective_roles(roles) & set(definition.required_permissions))


def _build_catalogue(ctx: CapabilityContext) -> tuple[list[CapabilityDescriptor], list[WorkflowDefinition]]:
    """No audit sink needed — `catalogue()` is a pure registry+role filter, no I/O. Same
    `NullLifecycleStore`-equivalent posture as any read-only introspection path in this codebase:
    `PostgresLifecycleStore` is used here (not `NullLifecycleStore`) because catalogue building
    should honestly reflect admin-disabled capabilities the same way `list_capabilities` does."""
    host = CapabilityHost(
        registry=get_capability_registry(),
        audit_sink=None,
        events=NullEventPublisher(),
        lifecycle=PostgresLifecycleStore(),
    )
    capabilities = [
        d for d in host.catalogue(ctx)
        if not d.permissions.requires_approval and not d.permissions.mutating
    ]
    workflows = [
        d for d in get_workflow_registry().definitions()
        if d.read_only and _workflow_is_visible(d, ctx.roles)
    ]
    return capabilities, workflows


def _build_plan_selection(parsed: dict[str, Any], capabilities: list[CapabilityDescriptor]) -> Selection:
    """Turns the LLM's raw `steps` JSON into a validated, ephemeral `WorkflowDefinition`, reusing
    the Composition Engine's own structural validation (`WorkflowStep`/`WorkflowDefinition`
    pydantic models, `WorkflowGraph`'s cycle/dangling-reference detection) rather than inventing a
    second validator. Raises on anything structurally wrong — the caller's broad `except Exception`
    degrades that to the same `kind="none"` fallback a malformed JSON response gets.

    A step naming a capability outside `capabilities` (hallucinated, or real but not offered) is
    deliberately NOT rejected here — it's still a structurally valid `WorkflowStep`. It's caught
    for real at execution time by `Planner.plan()`, the same enforcement every registered workflow
    already goes through.
    """
    raw_steps = parsed.get("steps") or []
    if not raw_steps or len(raw_steps) > _MAX_PLAN_STEPS:
        raise ValueError(f"plan has {len(raw_steps)} steps; expected 1-{_MAX_PLAN_STEPS}")

    steps = [WorkflowStep.model_validate(s) for s in raw_steps]
    by_name = {d.name: d for d in capabilities}
    required_permissions = sorted(
        {
            role
            for step in steps
            if step.capability in by_name
            for role in by_name[step.capability].permissions.required_roles
        }
    )

    definition = WorkflowDefinition(
        name=f"adhoc_{uuid.uuid4().hex[:8]}",
        version="0.0.0",
        title="Ad hoc plan",
        description=str(parsed.get("rationale") or "LLM-composed multi-capability plan")[:500],
        steps=steps,
        read_only=True,
        required_permissions=required_permissions,
        # Every step, not a curated subset — matches the two registered workflows' own convention
        # (both list every step id) but is load-bearing here specifically: unlike a registered
        # workflow, nobody hand-picked which steps matter, and _format_workflow_result only builds
        # artifacts/reads output from what's projected into WorkflowResult.output.
        expected_outputs=[step.id for step in steps],
    )
    WorkflowGraph(definition)  # raises InvalidWorkflowGraph on a cycle/dangling reference — no I/O

    return Selection(
        kind="plan",
        payload=parsed.get("payload") or {},
        plan_definition=definition.model_dump(mode="json"),
        rationale=str(parsed.get("rationale", "")),
        direct_reply=None,
    )


async def select_capability_or_workflow(
    user_text: str,
    ctx: CapabilityContext,
    replan_context: str | None = None,
    *,
    recalled_context: str | None = None,
    recent_artifact: dict[str, Any] | None = None,
    recent_turns: list[dict[str, str]] | None = None,
) -> Selection:
    """`replan_context` is set only on a re-planning round (app/graph/nodes/observe.py decided
    "replan" after a failure) — an extra system message steering the model away from repeating the
    same failed selection. `recalled_context` is set when app/memory/recall.py found relevant past
    analyses for this tenant/user (the Memory Layer's "continue yesterday's revenue analysis"
    case) — an extra system message giving the model real prior context to reference instead of
    asking the user to restate it. `recent_artifact` is Editable Artifacts' equivalent
    (app/artifacts/context.py's bounded projection of the artifact a follow-up message most likely
    means to edit) — an extra system message the model may set `edits_artifact_id` against.
    `recent_turns` is app/graph/nodes/_conversation_history.py's bounded transcript of THIS SAME
    conversation's own prior turns — distinct from `recalled_context` (which searches PAST
    conversations): this closes the "that claim"/"the first one we looked at" gap found live,
    where a plain follow-up within one active chat had no way to resolve at all before this param
    existed. All `None` (every call site before this increment, and every turn with nothing
    relevant found) leaves the prompt byte-identical to before any of these params existed."""
    from app.providers.model_router import get_model_router  # deferred, matches planner.py

    capabilities, workflows = _build_catalogue(ctx)

    messages = [
        {
            "role": "system",
            "content": _SYSTEM_PROMPT.format(
                current_datetime=datetime.now(timezone.utc).isoformat(),
                capabilities=json.dumps([_capability_candidate(d) for d in capabilities]),
                workflows=json.dumps([_workflow_candidate(d) for d in workflows]),
            ),
        },
    ]
    if recent_turns:
        transcript = "\n".join(f"{t['role']}: {t['text']}" for t in recent_turns)
        messages.append(
            {
                "role": "system",
                "content": (
                    f"Recent turns in this same conversation, oldest first:\n{transcript}\n"
                    "If the current message refers back to something said above (e.g. \"that "
                    "claim\", \"the first one we looked at\", a pronoun, or an implicit "
                    "continuation), resolve it from this transcript instead of asking the user to "
                    "repeat themselves. If the current message already gives its own specifics, "
                    "prefer those over the transcript."
                ),
            }
        )
    if recent_artifact:
        messages.append(
            {
                "role": "system",
                "content": (
                    f"The artifact currently in view (JSON): {json.dumps(recent_artifact, default=str)}\n"
                    "If the user's message is clearly asking to edit, extend, reformat, or compare "
                    "against THIS artifact (e.g. \"turn this into slides\", \"add another chart\", "
                    "\"compare with last month\"), set \"edits_artifact_id\" to its artifact_id and "
                    "reuse its real data (columns/rows/data/source_data above) when building your "
                    "payload — never invent placeholder rows. If the message is unrelated to it, "
                    "leave \"edits_artifact_id\" null."
                ),
            }
        )
    if recalled_context:
        messages.append(
            {
                "role": "system",
                "content": (
                    f"Relevant memory from this tenant's past conversations:\n{recalled_context}\n"
                    "If the user's message refers back to this (e.g. \"continue that analysis\", "
                    "\"that claim again\"), use it to fill in specifics they didn't restate."
                ),
            }
        )
    if replan_context:
        messages.append(
            {
                "role": "system",
                "content": (
                    f"This is a retry. Earlier attempt: {replan_context}. Choose a DIFFERENT "
                    "capability, workflow, or plan than whatever was just tried — or 'none' with "
                    "a direct_reply if nothing available can help. Never repeat the same failed "
                    "selection."
                ),
            }
        )
    messages.append({"role": "user", "content": user_text})

    try:
        router = get_model_router()
        response = await router.chat_with_usage(
            messages,
            task=TaskType.REASONING,
            temperature=0.0,
        )
        usage = response.usage
        llm_usage = {
            "purpose": "selection", "provider": usage.provider, "model": usage.model,
            "prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens,
            "total_tokens": usage.total_tokens, "latency_ms": usage.latency_ms,
        }
        parsed = json.loads(response.content)
        selection = (
            _build_plan_selection(parsed, capabilities)
            if parsed.get("kind") == "plan"
            else Selection.model_validate(parsed)
        )
        return selection.model_copy(update={"llm_usage": llm_usage})
    except Exception as exc:  # noqa: BLE001 — any parse/LLM/validation failure must not crash the turn
        logger.warning("Capability selection failed (%r); falling back to the planner's own fallback.", exc)
        return Selection(
            kind="none",
            rationale=f"Capability selection failed ({exc!r}); falling back.",
            direct_reply=None,  # None (not a string) is the signal planner.py uses to tell this
            # apart from a genuine "nothing fits" decision, which always sets a real direct_reply.
        )
