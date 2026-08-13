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
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field

from app.core.database import async_session
from app.core.dataset_queries import get_tenant_dataset, list_dataset_columns
from app.core.graph_state import GraphState  # noqa: F401  (referenced in docstrings/typing below)
from app.fabric.adapters import PostgresLifecycleStore, list_tenant_connections, resolve_internal_tenant_id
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

_CONNECTION_DISAMBIGUATION_GUIDANCE = """Some capabilities/workflows above include a "connections" \
field — this means this tenant has MORE THAN ONE real connection of the kind that capability/ \
workflow needs, and you must decide which one the user means rather than defaulting to any \
particular one:
  - If the message clearly identifies one (a name/topic matching a "display_name" in that list, \
or something said earlier in this conversation), use its "connection_id": for kind="capability", \
set the top-level "connection_id" field of your JSON response to it; for kind="workflow" or \
"plan", fill the matching "$var." variable(s) (e.g. a workflow variable literally named \
"connection_id_a") in "payload" with it, or set a plan step's own "connection_id" as described \
above.
  - If you CANNOT confidently tell which connection the user means, DO NOT GUESS — respond with \
kind="none" and a direct_reply that plainly asks which one they mean, listing the real options by \
their "display_name". Answering from the wrong one is silently wrong, not merely unhelpful; \
asking is always the safer choice when genuinely unsure.
This paragraph only concerns CHOOSING BETWEEN CONNECTIONS of the same connected data source — it \
has no bearing on anything else (which document, which claim, which record, etc.); do not let it \
make you more cautious about unrelated details than you would otherwise be."""
"""Layer 4: only interpolated into the system prompt (see `_connection_disambiguation_block`
below) on a turn where `multi_connections_by_type` is genuinely non-empty — an A/B test against
this exact codepath (in-process, real LLM, single-connection tenant, N=8 each) measured this
paragraph's presence alone raising an UNRELATED "which document do you mean" false-ask rate from
1/8 to 5/8 when left in unconditionally, even though the paragraph's own closing sentence already
said "needs no such choice — proceed normally" for the no-"connections"-field case. Explicit
disclaimer text inside the prompt does not reliably stop this kind of cross-topic priming;
omitting the paragraph entirely on the (overwhelmingly common) turns where it doesn't apply does."""


def _connection_disambiguation_block(multi_connections_by_type: dict[str, list[dict]]) -> str:
    return _CONNECTION_DISAMBIGUATION_GUIDANCE if multi_connections_by_type else ""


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

{connection_disambiguation_guidance}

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

A step may ALSO carry an optional "connection_id" — either "$var.name" (a variable you also add to \
"payload", e.g. {{"connection_id": "$var.connection_id_a"}} with "payload": {{"connection_id_a": \
"<a real connection_id>", ...}}) or a literal real connection_id — when that step's capability has \
a "connections" list (see below) and you know which one the user means. Omit it entirely when the \
capability has no "connections" list, or when only one connection exists.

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

Your "rationale" must accurately describe why you made this choice — never claim something was \
recalled from prior conversation turns, past analyses, or earlier context unless it is genuinely \
present in a "Recent turns in this same conversation" or recalled-context system message you \
actually received THIS turn (most turns receive neither — check before claiming either exists). \
If you choose kind="none" and answer a question about the tenant's own connected data from your \
own general/background knowledge rather than a real capability, say so honestly in both \
"rationale" and "direct_reply" (e.g. "general knowledge about this kind of system, not checked \
against this tenant's actual data") — never imply the answer came from checking real data, or \
from something established earlier in this conversation, when it did not.

Respond with ONLY a JSON object, no prose, matching this shape:

{{"kind": "capability"|"workflow"|"plan"|"none", \
"name": "<exact name from one of the lists above, or null if kind is 'workflow'/'plan'/'none'>", \
"steps": [<only present if kind is 'plan' — see the plan shape above; omit or empty otherwise>], \
"payload": {{<arguments for the chosen capability's input fields, the chosen workflow's listed \
variables, or the plan's "$var." bindings, as key/value pairs — empty object if kind is 'none'>}}, \
"edits_artifact_id": "<the artifact_id from 'The artifact currently in view' below, ONLY if this \
message is clearly an edit/follow-up on it (e.g. 'turn this into slides', 'add another chart', \
'compare with last month'); otherwise null>", \
"connection_id": "<ONLY when kind is 'capability' AND its catalogue entry has a \"connections\" \
list AND you confidently know which one the user means: a real \"connection_id\" from that list; \
otherwise null>", \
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
    connection_id: str | None = Field(
        default=None,
        description="Layer 4: LLM Ad Hoc Connection Disambiguation — set ONLY when `kind` is "
        "'capability' and the chosen capability is connector-backed with more than one candidate "
        "connection of its type (see the 'connections' field on that capability's catalogue "
        "entry). Untrusted, LLM-supplied: re-validated by `_enforce_connection_disambiguation` "
        "before this Selection is ever acted on — never trusted outright, same posture as "
        "`edits_artifact_id` above. A 'workflow'/'plan' selection carries its per-step connection "
        "choices inside `payload`/`plan_definition` instead (the Multi-Connection Querying "
        "foundation's existing `$var.`-resolved `WorkflowStep.connection_id` mechanism), so this "
        "field is unused for those kinds.",
    )
    llm_usage: dict[str, Any] | None = Field(
        default=None,
        description="Real token/latency numbers for the selection call that produced this "
        "Selection (app/core/graph_state.py's llm_calls trace) — set once, after the call "
        "succeeds, in select_capability_or_workflow itself. Same carrier-field precedent as "
        "plan_definition above; not part of what the LLM is asked to produce.",
    )


def _connections_for_types(
    connector_types: list[str], multi_connections_by_type: dict[str, list[dict]]
) -> list[dict]:
    """Layer 4: the flat `"connections"` list a catalogue entry surfaces, gathered across every
    connector type that entry touches which is still ambiguous (2+ real connections, not already
    resolved by an explicit `connection_id_hint` — see `_build_catalogue`). Flat, not grouped by
    type, matching `_capability_candidate`'s own "just enough to choose between" convention; a
    connection's id is only ever valid for the one connector type it belongs to, so there is no
    collision risk in flattening. Empty when nothing about this entry is ambiguous — the common
    case, and the only case for every capability/workflow registered before this increment."""
    return [c for t in connector_types if t in multi_connections_by_type for c in multi_connections_by_type[t]]


def _capability_candidate(
    descriptor: CapabilityDescriptor, *, multi_connections_by_type: dict[str, list[dict]] | None = None
) -> dict[str, Any]:
    """Deliberately flat, not the full JSON Schema — just enough for the model to choose between
    candidates and draft arguments, matching `rest_api.py`'s own established "just enough to have
    something to choose between" convention rather than bloating the prompt with a full contract."""
    schema = descriptor.input_schema
    required = set(schema.get("required", []))
    fields = [
        f"{name}{' (required)' if name in required else ''}: {info.get('type', 'any')}"
        for name, info in schema.get("properties", {}).items()
    ]
    candidate = {
        "kind": "capability",
        "name": descriptor.name,
        "title": descriptor.title,
        "description": descriptor.description,
        "fields": fields,
    }
    connections = _connections_for_types(descriptor.supported_connector_types, multi_connections_by_type or {})
    if connections:
        candidate["connections"] = connections
    return candidate


def _declared_variables(definition: WorkflowDefinition) -> list[str]:
    """A workflow has no single input schema — its `$var.name` placeholders are scattered inside
    each step's `input` template (see `workflow.py`'s module docstring). Recursively collects
    every referenced variable name so the model has something concrete to fill in.

    Also walks each step's own `connection_id` (Layer 4: LLM Ad Hoc Connection Disambiguation) —
    a `$var.`-referencing per-step connection override (Multi-Connection Querying foundation) is
    just as much a caller-supplied variable as anything in `input`, but lived in a sibling field
    `walk(step.input)` alone never reached. Confirmed live before this fix:
    `research.compare_corpora`'s own `connection_id_a`/`connection_id_b` variables were completely
    invisible to the selector, so the LLM had no way to know they existed at all."""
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
        walk(step.connection_id)
    return sorted(found)


def _workflow_candidate(
    definition: WorkflowDefinition,
    *,
    capabilities_by_name: dict[str, CapabilityDescriptor] | None = None,
    multi_connections_by_type: dict[str, list[dict]] | None = None,
) -> dict[str, Any]:
    candidate = {
        "kind": "workflow",
        "name": definition.name,
        "title": definition.title,
        "description": definition.description,
        "variables": _declared_variables(definition),
    }
    types_touched = {
        t
        for step in definition.steps
        for t in ((capabilities_by_name or {}).get(step.capability).supported_connector_types
                  if (capabilities_by_name or {}).get(step.capability) else [])
    }
    connections = _connections_for_types(list(types_touched), multi_connections_by_type or {})
    if connections:
        candidate["connections"] = connections
    return candidate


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


async def _build_catalogue(
    ctx: CapabilityContext,
) -> tuple[
    list[CapabilityDescriptor],
    list[WorkflowDefinition],
    dict[str, list[dict]],
    dict[str, CapabilityDescriptor],
]:
    """No audit sink needed — `catalogue()` is a pure registry+role filter, no I/O for the
    capability/workflow lists themselves. Same `NullLifecycleStore`-equivalent posture as any
    read-only introspection path in this codebase: `PostgresLifecycleStore` is used here (not
    `NullLifecycleStore`) because catalogue building should honestly reflect admin-disabled
    capabilities the same way `list_capabilities` does.

    Now `async` (Layer 4: LLM Ad Hoc Connection Disambiguation) — the ONE new piece of real I/O is
    `list_tenant_connections`, and only reached at all when some offered capability or workflow
    step is connector-backed (`supported_connector_types` non-empty); the overwhelmingly common
    0-or-1-connection case still does that one query but touches nothing else new. Returns two
    additional values beyond the original `(capabilities, workflows)`:

    - `multi_connections_by_type`: connector types that are GENUINELY ambiguous for this turn —
      2+ real connections of that type exist AND `ctx.connection_id` (the caller's own explicit
      `connection_id_hint`, never overridden by LLM inference — see `_capability_context.py`)
      doesn't already resolve it. A type resolved by the hint is dropped entirely here, so it is
      never even shown to the LLM as something to decide — the hint has already decided it.
    - `capabilities_by_name`: every descriptor consulted while computing the above, keyed by name
      — a strict superset of `{d.name: d for d in capabilities}` that also covers capabilities
      reachable only as a workflow step (not necessarily independently offered). Handed to
      `_enforce_connection_disambiguation` so it never needs its own I/O.
    """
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

    capabilities_by_name = {d.name: d for d in capabilities}
    referenced_types: set[str] = set()
    for d in capabilities:
        referenced_types.update(d.supported_connector_types)
    for wf in workflows:
        for step in wf.steps:
            descriptor = capabilities_by_name.get(step.capability)
            if descriptor is None:
                try:
                    descriptor = host.describe(step.capability, step.version, ctx)
                except Exception:  # noqa: BLE001 — an unresolvable step capability is not this
                    # function's problem to report; Planner.plan() is the real enforcement point.
                    continue
                capabilities_by_name[step.capability] = descriptor
            referenced_types.update(descriptor.supported_connector_types)

    multi_connections_by_type: dict[str, list[dict]] = {}
    if referenced_types:
        all_connections = await list_tenant_connections(ctx.tenant_id)
        for conn_type in referenced_types:
            candidates = all_connections.get(conn_type, [])
            if len(candidates) < 2:
                continue  # 0 or 1 connections of this type — nothing to disambiguate
            if ctx.connection_id and any(c["connection_id"] == ctx.connection_id for c in candidates):
                continue  # explicit connection_id_hint already resolves this type
            multi_connections_by_type[conn_type] = candidates

    return capabilities, workflows, multi_connections_by_type, capabilities_by_name


_STEP_REF_RE = re.compile(r"^\$steps\.([A-Za-z0-9_\-]+)(?:\.([A-Za-z0-9_\-]+))?")

_FOR_EACH_OUTPUT_FIELDS = frozenset({"items", "items_evaluated", "items_failed"})
"""What a for-each step actually emits — see `_run_for_each_step` in the composition engine, which
aggregates per-item results under these keys rather than passing through the capability's own
output model. Mirrored here rather than imported because this module validates a plan without
importing the engine's internals; the composition tests own keeping the two honest."""


def _step_references(value: Any) -> list[str]:
    """Every `$steps.…` placeholder anywhere inside a step's `input` template or `for_each`."""
    if isinstance(value, str):
        return [value] if value.startswith("$steps.") else []
    if isinstance(value, dict):
        return [ref for v in value.values() for ref in _step_references(v)]
    if isinstance(value, list):
        return [ref for v in value for ref in _step_references(v)]
    return []


def _validate_step_output_references(
    steps: list[WorkflowStep], by_name: dict[str, CapabilityDescriptor]
) -> None:
    """Reject a plan that reads a field the producing capability does not actually return.

    Real failure, reproduced twice (2026-08-10 Q16, 2026-08-11 provider-name resolution). The model
    composed `data.query_uploads` -> for_each `$steps.q.rows` -> `data.resolve_provider_names`.
    There is no `rows` field on that output — it is `data` — so `_resolve_dotted` returned None (its
    documented "a typo'd path yields an empty field, not a crash" contract), and the plan died two
    layers later as `for_each source '$steps.q.rows' did not resolve to a list (got NoneType)`.

    That message names the symptom and not the cause, so the replan had nothing to correct and
    guessed a different wrong field; the second failure exhausted the round budget and the turn
    ended by asking the user which column held the clinician identifiers — a column the plan had
    just queried. A wrong field name became an unanswerable question.

    The `None`-on-typo contract is right for a hand-written workflow, where a human reads the
    output model and a mistake is caught in review. It is wrong for a plan an LLM composes at
    runtime from capability descriptions, because guessing a plausible field name is exactly the
    failure mode to expect. So this checks the guess against the declared `output_model` here,
    where hallucinated capability NAMES are already the caller's concern, and refuses the plan
    before any capability runs — with the real field names in the message, so the retry is informed
    rather than another guess.

    Capabilities absent from `by_name` are skipped deliberately, preserving this function's
    established division of labour: an unknown capability name stays `Planner.plan()`'s to reject.
    """
    step_ids = {step.id for step in steps}
    for step in steps:
        for ref in _step_references(step.input) + _step_references(step.for_each or ""):
            match = _STEP_REF_RE.match(ref)
            if match is None:
                continue
            source_id, field = match.group(1), match.group(2)
            if source_id not in step_ids:
                raise ValueError(f"step {step.id!r} reads {ref!r}, but no step {source_id!r} exists")
            if field is None:
                continue  # whole-output reference — always valid

            producer = next(s for s in steps if s.id == source_id)

            if producer.for_each:
                # A for-each step does not emit its capability's own output shape: the engine
                # aggregates the per-item results into {items, items_evaluated, items_failed}
                # (`_run_for_each_step`). Validating those reads against the capability's model
                # would reject `$steps.<id>.items` — the documented way to consume a fan-out, and
                # exactly what the registered `insight.compare_datasets` workflow does.
                if field not in _FOR_EACH_OUTPUT_FIELDS:
                    raise ValueError(
                        f"step {step.id!r} reads {ref!r}, but {source_id!r} is a for-each step, "
                        f"whose output fields are: {', '.join(sorted(_FOR_EACH_OUTPUT_FIELDS))}"
                    )
                continue

            descriptor = by_name.get(producer.capability)
            output_model = getattr(descriptor, "output_model", None) if descriptor else None
            if output_model is None:
                continue  # nothing declared to check against
            fields = set(getattr(output_model, "model_fields", {}))
            if fields and field not in fields:
                raise ValueError(
                    f"step {step.id!r} reads {ref!r}, but {producer.capability!r} returns no field "
                    f"{field!r} — its fields are: {', '.join(sorted(fields))}"
                )



async def _plan_with_one_correction(
    parsed: dict[str, Any],
    capabilities: list[CapabilityDescriptor],
    *,
    router: Any,
    messages: list[dict[str, str]],
) -> tuple[Selection, dict[str, Any] | None]:
    """Build the plan; on a validation failure, show the model its own error and let it fix it.

    Validation alone made things worse before this. Catching `$steps.q.rows` at plan time stopped
    the wasted execution and the nonsense follow-up question, but a rejected plan fell through the
    caller's broad `except` to the generic fallback — so the user went from a confusing question to
    "Something went wrong reaching the connected data source", which is no better and arguably less
    honest.

    The error text already contains exactly what is needed to fix it ("returns no field 'rows' —
    its fields are: answer, confidence, data, ..."), and the model that wrote the plan is the one
    that can act on it. Feeding it back is the same shape as the tabular connector's single retry
    of a declined quantitative classification: bounded to one extra call, taken only on the
    specific failure it can repair, and never a substitute for the check itself — the corrected
    plan is validated again on exactly the same terms and is dropped if it is still wrong.
    """
    try:
        return _build_plan_selection(parsed, capabilities), None
    except ValueError as exc:
        # Captured here: Python unbinds `exc` at the end of the except block, so reading it below
        # would NameError on precisely the path this function exists to handle.
        problem = str(exc)
        logger.info("Plan failed reference validation; asking the model to correct it once: %s", problem)

    correction = (
        f"The plan you just produced is invalid: {problem}\n"
        "Reply with the corrected plan as the same JSON object. Use only field names listed above "
        "for that step's capability; do not invent a field. If no listed field carries what you "
        "need, choose a different approach instead of guessing."
    )
    response = await router.chat_with_usage(
        [*messages, {"role": "assistant", "content": json.dumps(parsed)},
         {"role": "user", "content": correction}],
        task=TaskType.REASONING,
        temperature=0.0,
    )
    usage = response.usage
    retry_usage = {
        "purpose": "selection_plan_correction", "provider": usage.provider, "model": usage.model,
        "prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens,
        "total_tokens": usage.total_tokens, "latency_ms": usage.latency_ms,
    }
    corrected = json.loads(response.content)
    if corrected.get("kind") != "plan":
        return Selection.model_validate(corrected), retry_usage
    # Re-validated on identical terms — a correction that is still wrong is still refused.
    return _build_plan_selection(corrected, capabilities), retry_usage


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
    _validate_step_output_references(steps, by_name)

    return Selection(
        kind="plan",
        payload=parsed.get("payload") or {},
        plan_definition=definition.model_dump(mode="json"),
        rationale=str(parsed.get("rationale", "")),
        direct_reply=None,
    )


def _ask_which_connection(candidates: list[dict]) -> Selection:
    """The one, shared 'don't guess' response every disambiguation failure below produces — a
    numbered list of REAL options by their real `display_name`, cheap backend-only mitigation for
    the round-trip risk (no structured connection-picker UI exists — no frontend is reachable in
    this environment at all, a confirmed scope boundary from an earlier increment). A distinct,
    greppable `rationale` prefix keeps this failure class traceable separately from a genuine
    'nothing fits' none-selection."""
    options = "\n".join(f"{i}. {c['display_name']}" for i, c in enumerate(candidates, start=1))
    return Selection(
        kind="none",
        rationale="connection disambiguation required: multiple real connections match this "
        "request and none was confidently specified.",
        direct_reply=(
            "I can help with that, but you have more than one connected data source that could "
            f"answer it — which one did you mean?\n{options}"
        ),
    )


_FALSE_MEMORY_PHRASES = (
    "prior conversation", "previous conversation", "already known from",
    "previously discussed", "earlier in this conversation", "recalled from",
    "established earlier", "as we discussed", "as previously",
)
"""Real bug found live (2026-08-09): on a genuinely fresh conversation (recent_turns and
recalled_context both empty — nothing about prior context was ever in the prompt this turn), the
selection LLM's own free-text `rationale` claimed the answer was "already known from prior
conversation memory" — a claim with no textual basis in anything it actually received. Adding a
prompt instruction asking for an honest rationale did NOT change this: at temperature=0.0, three
separate live retries against production produced the byte-identical false claim every time — the
same "a soft instruction the LLM might not follow isn't a caveat a caller can rely on" lesson
Finding 2 (data.query_uploads' sample-size disclosure) already established this session, applied
here to a free-text claim instead of a numeric fact. Unlike that fix, this text can't be replaced
wholesale with a fixed template (the LLM's own reasoning is real and worth keeping) — instead this
narrowly catches the one thing the CODE can prove false with certainty: a memory/recall claim when
the code itself knows, unambiguously, that no prior-turn or recalled-context material was ever
provided this call."""


def _correct_false_memory_claim(
    selection: "Selection", *, recent_turns: list[dict[str, str]] | None, recalled_context: str | None
) -> "Selection":
    if recent_turns or recalled_context:
        return selection  # real context WAS provided — nothing here is checkably false
    rationale_lower = selection.rationale.lower()
    if not any(phrase in rationale_lower for phrase in _FALSE_MEMORY_PHRASES):
        return selection
    logger.warning(
        "Selection rationale claimed prior conversation memory that was never provided this "
        "turn — correcting deterministically. Original rationale: %r", selection.rationale,
    )
    return selection.model_copy(update={
        "rationale": (
            "Answered from general/background knowledge, not from this conversation's own prior "
            "turns or any recalled context — none was provided this turn. (Automatically "
            "corrected: the model's own stated rationale incorrectly claimed otherwise.)"
        )
    })


def _enforce_connection_disambiguation(
    selection: Selection,
    *,
    capabilities_by_name: dict[str, CapabilityDescriptor],
    workflow_lookup: Callable[[str], WorkflowDefinition],
    multi_connections_by_type: dict[str, list[dict]],
) -> Selection:
    """Layer 4's actual safety mechanism — pure, deterministic, no I/O, no LLM. Called at the end
    of `select_capability_or_workflow`, AFTER `_build_plan_selection` has already turned a raw
    "plan" JSON blob into a real, structurally-validated `WorkflowStep` list, so this only ever
    inspects trustworthy shapes, never raw LLM JSON.

    What this closes, precisely (see the plan's "real risk model"): a hallucinated, wrong-tenant,
    or wrong-connector-type `connection_id` is ALREADY rejected deterministically deep in the
    stack (`ConnectionCredentialResolver.resolve`, `ConnectorCapability._validate_connection_type`)
    — this function does not need to re-prove that. The one hole nothing else catches is
    `connection_id=None` (or any value that isn't one of the tenant's own real connections of the
    right type) being silently treated as "use the default" when 2+ real candidates exist and the
    turn's own `connection_id_hint` didn't already resolve it — `multi_connections_by_type` (built
    by `_build_catalogue`) is already filtered down to exactly that ambiguous set, so any mismatch
    found here is a genuine, unresolved ambiguity, never a false alarm on an already-hinted type.

    `multi_connections_by_type` empty is the overwhelming common case (every tenant with 0 or 1
    connections per type, and any turn already resolved by an explicit hint) — a guaranteed no-op,
    verified by a literal golden-path snapshot test rather than left to inference.
    """
    if not multi_connections_by_type or selection.kind not in ("capability", "plan", "workflow"):
        return selection

    if selection.kind == "capability":
        descriptor = capabilities_by_name.get(selection.name or "")
        if descriptor is None:
            return selection  # hallucinated/unknown name — not this function's problem; see module docstring
        candidates = _connections_for_types(descriptor.supported_connector_types, multi_connections_by_type)
        if not candidates:
            return selection
        valid_ids = {c["connection_id"] for c in candidates}
        if selection.connection_id in valid_ids:
            return selection
        return _ask_which_connection(candidates)

    if selection.kind == "plan":
        # Reconstructed from the already-validated plan_definition (real WorkflowStep objects),
        # never re-parsed from raw LLM JSON — _build_plan_selection already did that validation.
        #
        # Deliberately stricter here than the "workflow" branch below: EVERY step of an ad hoc
        # plan was just composed by the LLM this same turn, so a step with NO connection_id at
        # all touching an ambiguous type is exactly as suspect as one with an explicit wrong
        # value — both would silently fall back to the run's default connection. A named
        # workflow's un-overridden step, by contrast, was a human author's earlier deliberate
        # choice (see that branch's own comment) — the two are not analogous, so they are not
        # handled identically on purpose.
        definition = WorkflowDefinition.model_validate(selection.plan_definition)
        for step in definition.steps:
            descriptor = capabilities_by_name.get(step.capability)
            if descriptor is None:
                continue
            candidates = _connections_for_types(descriptor.supported_connector_types, multi_connections_by_type)
            if not candidates:
                continue
            valid_ids = {c["connection_id"] for c in candidates}
            if step.connection_id and step.connection_id.startswith(VAR_PREFIX):
                chosen = selection.payload.get(step.connection_id[len(VAR_PREFIX):])
            else:
                # A literal value (including a for_each step's own "$item", which is NOT a "$var."
                # reference and is never a real connection_id) — checked the same way a $var.
                # -resolved one is, so "$item" fails this membership test exactly like a missing
                # variable would, deliberately: a for_each fan-out cannot vary its connection per
                # item today (engine.py — out of scope, documented limitation), so any attempt to
                # do so is rejected here rather than silently using one fixed connection nobody
                # actually chose.
                chosen = step.connection_id
            if chosen not in valid_ids:
                return _ask_which_connection(candidates)
        return selection

    # kind == "workflow": walk the REAL registered WorkflowDefinition's own steps (now correctly
    # surfaced by the §0 _declared_variables fix), checking selection.payload the same way.
    try:
        definition = workflow_lookup(selection.name or "")
    except Exception:  # noqa: BLE001 — an unresolvable workflow name is not this function's
        # problem to report; capability_agent_node's own resolve call is the real enforcement point.
        return selection
    for step in definition.steps:
        if not (step.connection_id and step.connection_id.startswith(VAR_PREFIX)):
            continue  # a named workflow's own literal connection_id (if any) was a human author's
            # deliberate choice, not something this turn's selection could have gotten wrong
        descriptor = capabilities_by_name.get(step.capability)
        if descriptor is None:
            continue
        candidates = _connections_for_types(descriptor.supported_connector_types, multi_connections_by_type)
        if not candidates:
            continue
        valid_ids = {c["connection_id"] for c in candidates}
        var_name = step.connection_id[len(VAR_PREFIX):]
        if selection.payload.get(var_name) not in valid_ids:
            return _ask_which_connection(candidates)
    return selection


async def _hinted_upload_dataset(ctx: CapabilityContext) -> dict[str, str] | None:
    """`ctx.connection_id` (== `turn_input.connection_id_hint`, see `_capability_context.py`) only
    ever gets checked against `list_tenant_connections` today (`_build_catalogue`'s
    `multi_connections_by_type`) — the registered-`Connection` table, a completely different thing
    from an uploaded `StructuredDataset`. That's why a frontend-supplied `connection_id_hint`
    pointing at a dataset_id was silently doing nothing: nothing ever looked it up as a dataset.

    Resolves the hint against `structured_datasets` specifically, tenant-scoped exactly like the
    dashboard endpoints (`get_tenant_dataset`, same cross-tenant-existence-hiding convention) — so
    a hallucinated or cross-tenant id resolves to `None` here exactly as it would there, never
    trusted outright. Returns just enough for one prompt sentence, not the whole row."""
    if not ctx.connection_id:
        return None
    try:
        dataset_uuid = uuid.UUID(ctx.connection_id)
    except ValueError:
        return None  # not a UUID at all -> definitely not a dataset id; let the normal connection-hint path (if any) handle it

    internal_tenant_id = await resolve_internal_tenant_id(ctx.tenant_id)
    if internal_tenant_id is None:
        return None

    async with async_session() as session:
        dataset = await get_tenant_dataset(session, uuid.UUID(internal_tenant_id), dataset_uuid)
        if dataset is None or dataset.status != "ready":
            return None
        columns = await list_dataset_columns(session, dataset.dataset_id)
    return {
        "dataset_id": str(dataset.dataset_id),
        "display_name": dataset.display_name,
        # Carried so `_require_dataset_grounding` can tell a question about THIS dataset from an
        # unrelated one, without a second round trip.
        "column_names": [c.column_name for c in columns],
    }


_DATASET_REFERENCE_WORDS = frozenset({
    "dataset", "datasets", "data", "file", "spreadsheet", "upload", "uploaded",
    "records", "rows", "columns", "fields", "table",
})


def _mentions_the_dataset(user_text: str, dataset: dict[str, Any]) -> bool:
    """Is this question about the dataset the user currently has selected?

    Deliberately narrow and lexical. It answers only "could the selected dataset possibly be the
    subject here?", which is enough to decide whether declining to look at it is a defect — a
    question that names no column, no dataset word, and not the dataset itself is one the model is
    entitled to answer from general knowledge.
    """
    words = {w for w in re.split(r"[^a-z0-9]+", user_text.lower()) if w}
    if words & _DATASET_REFERENCE_WORDS:
        return True
    if any(w for w in re.split(r"[^a-z0-9]+", dataset["display_name"].lower()) if w and w in words):
        return True
    # A single distinctive column word is enough. Requiring EVERY token of a column name missed
    # "if you were coaching a clinician in the highest-workload cohort, what would you investigate
    # first?" — unmistakably about the dataset, but `Clinician Name` needs "name" and
    # `Clinician Type` needs "type", so neither matched and the answer came back as generic
    # coaching advice with no data in it at all. Short tokens are ignored so an `id`/`no` column
    # cannot make every message look like a dataset question; the cost of a false positive here is
    # only an extra grounding lookup, while the cost of a false negative is an ungrounded answer.
    return any(
        len(token) >= 4 and token in words
        for name in dataset.get("column_names", ())
        for token in re.split(r"[^a-z0-9]+", name.lower())
    )


def _require_dataset_grounding(
    selection: Selection,
    *,
    user_text: str,
    dataset: dict[str, Any] | None,
    capabilities_by_name: dict[str, CapabilityDescriptor],
) -> Selection:
    """Refuse to answer a question ABOUT a selected dataset without looking at the dataset.

    Real defect found live (2026-08-10, analyst field test). Asked "what data-quality limitations
    could materially affect the conclusions we draw from this dataset?", the selector chose no
    capability at all — its own rationale conceded the tools existed ("they can return schema or
    run queries") and declined them anyway — and the answer was a plausible, fluent, entirely
    generic lecture: a mix of ICD-10 and SNOMED codes, implausible lengths of stay, zip-code
    suppression. None of it was true of the dataset in front of it, which has no diagnosis codes,
    no stays and no zip codes; what it does have — 31% of values exactly zero, 124 of 385 metrics
    covering fewer than 30 clinicians, and a single reporting period that rules out every
    trend question — went unmentioned, because nothing looked.

    This is the false-memory defect in another costume: an ungrounded assertion offered with the
    same confidence as a grounded one. Same remedy, for the same reason — a prompt asking the model
    to check first is advice it can decline, so the code declines on its behalf.
    """
    if dataset is None or selection.kind != "none":
        return selection
    if not _mentions_the_dataset(user_text, dataset):
        return selection  # genuinely off-topic; general knowledge is the right source
    if _SCHEMA_GROUNDING_CAPABILITY not in capabilities_by_name:
        return selection
    logger.warning(
        "Selection declined every capability for a question about the selected dataset %r — "
        "forcing %s so the answer is grounded. Original rationale: %r",
        dataset["display_name"], _SCHEMA_GROUNDING_CAPABILITY, selection.rationale,
    )
    return selection.model_copy(update={
        "kind": "capability",
        # `name`/`payload`, the fields planner.py actually reads — `model_copy` does not validate,
        # so inventing a plausible-looking field here silently produces a nameless selection that
        # the executor reports as an unknown tool.
        "name": _SCHEMA_GROUNDING_CAPABILITY,
        "payload": {},
        "connection_id": dataset["dataset_id"],
        "direct_reply": None,
        "rationale": (
            f"The question is about the selected dataset, so it is answered from that dataset's "
            f"real profile rather than from background knowledge. (Automatically corrected: the "
            f"model chose to answer without looking. Its own reason was: {selection.rationale})"
        ),
    })


_SCHEMA_GROUNDING_CAPABILITY = "data.schema_uploads"
"""The capability that describes an uploaded dataset from its actual contents — column
cardinalities, real distinct values, numeric statistics, blank and zero counts. Which makes it the
right floor for any dataset question the selector would otherwise answer from nothing."""


def _uploaded_dataset_hint_block(dataset: dict[str, str]) -> str:
    return (
        f"The user has an uploaded dataset explicitly selected right now: "
        f'"{dataset["display_name"]}" (dataset_id: {dataset["dataset_id"]}).\n'
        'If the message is a question about data (a metric, a trend, a comparison — anything that '
        'sounds like it could be answered from a spreadsheet), strongly prefer '
        '"data.query_uploads" over "data.query" or any other generic query capability, and set '
        f'"connection_id" to "{dataset["dataset_id"]}". Only choose something else if the message '
        "clearly isn't about this dataset at all."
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
    existed. `ctx.connection_id` (== `turn_input.connection_id_hint`) is separately resolved
    against `structured_datasets` here (`_hinted_upload_dataset`) — it was previously only ever
    checked against registered `Connection` rows (`multi_connections_by_type`, built from
    `list_tenant_connections`), so a frontend hinting an uploaded dataset's id had no effect on
    this prompt at all; that gap is what let the planner route to the generic `data.query`
    capability instead of `data.query_uploads` even when a dataset was explicitly selected. All
    `None`/not-a-dataset-id (every call site before this increment, and every turn with nothing
    relevant found) leaves the prompt byte-identical to before any of these params existed."""
    from app.providers.model_router import get_model_router  # deferred, matches planner.py

    capabilities, workflows, multi_connections_by_type, capabilities_by_name = await _build_catalogue(ctx)
    hinted_dataset = await _hinted_upload_dataset(ctx)

    messages = [
        {
            "role": "system",
            "content": _SYSTEM_PROMPT.format(
                current_datetime=datetime.now(timezone.utc).isoformat(),
                connection_disambiguation_guidance=_connection_disambiguation_block(multi_connections_by_type),
                capabilities=json.dumps(
                    [_capability_candidate(d, multi_connections_by_type=multi_connections_by_type) for d in capabilities]
                ),
                workflows=json.dumps(
                    [
                        _workflow_candidate(
                            d,
                            capabilities_by_name=capabilities_by_name,
                            multi_connections_by_type=multi_connections_by_type,
                        )
                        for d in workflows
                    ]
                ),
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
    if hinted_dataset:
        messages.append({"role": "system", "content": _uploaded_dataset_hint_block(hinted_dataset)})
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
        if parsed.get("kind") == "plan":
            selection, retry_usage = await _plan_with_one_correction(
                parsed, capabilities, router=router, messages=messages,
            )
            if retry_usage is not None:
                llm_usage = retry_usage
        else:
            selection = Selection.model_validate(parsed)
        selection = _enforce_connection_disambiguation(
            selection,
            capabilities_by_name=capabilities_by_name,
            workflow_lookup=get_workflow_registry().resolve,
            multi_connections_by_type=multi_connections_by_type,
        )
        logger.info(
            "Selection context this turn: recent_turns=%s recalled_context=%s rationale=%r",
            bool(recent_turns), repr(recalled_context)[:200] if recalled_context else None, selection.rationale,
        )
        selection = _correct_false_memory_claim(
            selection, recent_turns=recent_turns, recalled_context=recalled_context
        )
        selection = _require_dataset_grounding(
            selection, user_text=user_text, dataset=hinted_dataset,
            capabilities_by_name=capabilities_by_name,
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
