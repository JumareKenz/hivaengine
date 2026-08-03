# Phase 4 — Capability Composition Engine

2026-08-01. Builds a generic execution layer above the Intelligence Fabric (Phase 1/1.5/2/RC1/
Phase 3): declarative multi-capability workflows that plan, execute, collect evidence, and compose
one response, without a new hand-written composite class per workflow. Nothing in the fabric core,
existing capabilities, governance, audit, or lifecycle changes — the engine sits above all of it
and reuses every governance guarantee unchanged. See
[ADR-010](adr/ADR-010-capability-composition-engine.md) for the two real design decisions
(introspection-through-a-port, approval halts rather than a second gate).

## 1. What this is not

Not autonomous AI. A workflow is a fixed, author-declared sequence of capability calls; nothing
in the engine plans dynamically, chooses which capability to call, or interprets a value to decide
what happens next. `depends_on` controls ordering/parallelism only — there is no conditional or
branching execution ("skip step B if step A's verdict is false"), because that would be exactly
the business-logic-bearing expression language the engine is built to avoid holding.

## 2. Architecture

Core (pure — Pydantic and Protocols only, no I/O, per ADR-001) lives in
`shared/fabric/composition/`:

| File | Responsibility |
|---|---|
| `workflow.py` | `WorkflowDefinition`, `WorkflowStep`, `RetryPolicy` — the declarative shape. |
| `graph.py` | `WorkflowGraph` — DAG validation (dangling `depends_on`, cycles, undeclared data dependencies) and topological batching. |
| `context.py` | `WorkflowExecutionContext` — frozen, workflow-scoped counterpart to `CapabilityContext`. |
| `plan.py` | `Planner`, `ExecutionPlan` — resolves every step against the live catalogue through `CapabilityIntrospector`. |
| `evidence.py` | `StepEvidence`, `build_evidence` — what gets recorded per step. |
| `engine.py` | `ExecutionEngine` — runs a plan through `CapabilityInvoker`. |
| `composer.py` | `ResultComposer`, `WorkflowResult` — merges evidence/results into one response. |
| `registry.py` | `WorkflowRegistry` — `(name, version)`-keyed, same shape as `CapabilityRegistry`. |
| `errors.py` | `WorkflowError` hierarchy, mirroring `shared/fabric/contracts/errors.py`. |

New port: `shared/fabric/ports/introspection.py` (`CapabilityIntrospector`) — see ADR-010 for why
this exists and why `CapabilityHost` satisfies it with no new adapter code.

Orchestrator-specific (not core): `orchestrator/app/fabric/workflows.py` registers the two real
example workflows below (`build_workflow_registry()`, `get_workflow_registry()` lazy singleton,
mirroring `app/fabric/registry.py`). `orchestrator/app/api/v2/workflows.py` exposes them over
HTTP.

## 3. Workflow model

A `WorkflowStep`'s `input` is a JSON template. Two placeholder forms are substituted by the
Execution Engine — nothing else is interpreted:

- `"$var.name"` — the workflow's own caller-supplied parameter (e.g. `claim_id`).
- `"$steps.step_id.path.to.value"` — a value already present in an earlier step's raw output,
  pulled by dotted path (or the whole output dict, with no path). The referenced `step_id` MUST
  be declared in that step's `depends_on` — `WorkflowGraph` rejects a workflow where a data
  dependency and its scheduling dependency disagree.

Substitution recurses through nested dicts and lists, so a step can build a templated request body
— including a single-row `data: list[dict]` payload for `reporting.render` — without the engine
performing any aggregation, transformation, or computation on the values it moves.

## 4. API

| Route | Purpose |
|---|---|
| `GET /api/v2/workflows` | List registered workflows (name/version/description/steps/permissions). |
| `GET /api/v2/workflows/{name}` | Full definition, including each step's capability and dependencies. |
| `POST /api/v2/workflows/validate` | Build an `ExecutionPlan` for the caller's own context — reports exactly what THIS caller could run, without executing anything. |
| `POST /api/v2/workflows/execute` | Plan, then run. Returns the full `WorkflowResult` (every step's raw result, evidence, and the `expected_outputs` projection). Rate-limited per `(tenant, workflow_name)`. |

## 5. SDK

`HivaClient` (`shared/fabric/sdk/client.py`): `list_workflows()`, `describe_workflow()`,
`validate_workflow()`, `execute_workflow()` — same typed-error unwrapping as the capability
methods, extended with the `WorkflowError` codes.

## 6. Real example workflows

Both registered at version `0.1.0`, both `read_only=True` (every composed step is non-mutating).
The user's illustrative step names (`claims.anomaly_detection`, `revenue.assess_claim`,
`knowledge.search`, `reporting.generate`) don't exist in this codebase; both workflows below use
the real, currently-registered capability names and their real input/output fields.

### `revenue_integrity.claim_assessment_and_report`

Replaces the illustrative `claims.validate → claims.anomaly_detection → revenue.assess_claim →
knowledge.search → reporting.generate`.

| step id | capability | input | depends_on |
|---|---|---|---|
| `validate` | `claims.validate` | `claim_id` (from `$var.claim_id`), `include_ai_recommendation: false` | — |
| `anomaly` | `claims.anomaly` | `claim_id` | `validate` |
| `assess` | `revenue_integrity.assess_claim` | `claim_id` | `anomaly` |
| `research` | `knowledge.answer` | `question` (from `$var.research_question`, caller-supplied — e.g. a policy lookup relevant to the claim) | `assess` |
| `report` | `reporting.render` | one CSV row templated from `$steps.assess.claim_id`, `.assessment.action`, `.assessment.degraded`, `.assessment.rationale`, and `$steps.research.answer`, `.confidence_score` | `assess`, `research` |

`required_permissions: [org_admin, org_viewer]` — the union of `claims.validate`/`claims.anomaly`/
`revenue_integrity.assess_claim`/`knowledge.answer`'s `org_admin` and `reporting.render`'s
`org_viewer`. `expected_outputs: [assess, research, report]`.

### `knowledge.investigation`

Replaces the illustrative `knowledge.search → Universal Query → Generate Summary`. "Universal
Query" is `data.query`. There is no separate "Generate Summary" capability — `knowledge.answer`'s
own `answer` field already *is* the grounded natural-language summary, so inventing a second
summarization capability would fabricate one that doesn't exist. The last step instead renders
that summary plus the structured-query result as one document.

| step id | capability | input | depends_on |
|---|---|---|---|
| `search` | `knowledge.answer` | `question` (from `$var.question`) | — |
| `query` | `data.query` | `question` (from `$var.data_question`) | — (parallel with `search`) |
| `summary` | `reporting.render` | one CSV row templated from `$var.question`, `$steps.search.answer`, `.confidence_level`, `$var.data_question`, `$steps.query.answer`, `.confidence` | `search`, `query` |

`required_permissions: [org_admin, org_viewer]` — `knowledge.answer` requires `org_admin`,
`data.query` requires nothing beyond authentication, `reporting.render` requires `org_viewer`.
`expected_outputs: [search, query, summary]`.

## 7. Explicitly out of scope

- No workflow-authoring UI.
- No persistent workflow-run history table — each step already gets its own durable audit pair via
  `CapabilityHost.invoke()` (unchanged); a `WorkflowRun` store is a distinct, larger feature
  (analogous to `conversations`), not requested here. Workflow execution is a stateless request,
  not a LangGraph-checkpointed turn.
- No YAML or other external workflow-file loading — `WorkflowDefinition` is Python-constructed,
  Pydantic-validated, JSON-serializable data, consistent with how every other capability family
  registers itself. Nothing in `services/ai` depends on a YAML library today.
- No conditional/branching execution — see §1.
- No new approval mechanism — `ApprovalRequired` from a composed capability halts the workflow and
  points at the existing conversational governance route. See ADR-010.
