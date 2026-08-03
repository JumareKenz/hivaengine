# ADR-010: The Composition Engine plans through a port, executes through the existing invoker, and never builds a second approval gate

Date: 2026-08-01 · Status: accepted · Phase: 4

## Context

Every composition shipped through Phase 2/3 (`revenue_integrity.assess_claim`,
`revenue_integrity.portfolio_report`) is a hand-written Python class that hard-codes which
capabilities it calls and in what order. The user asked for a generic execution layer above the
Intelligence Fabric: declarative multi-capability workflows (plan → execute → collect evidence →
compose one response) that require writing no new composite class per workflow, while remaining
"completely modular" and adding "no business logic" to the engine itself — existing capabilities,
governance, audit, and lifecycle must all be reused unchanged.

Two design questions needed an explicit decision:

1. A Planner needs to check that every step names a capability that really exists, that the
   caller is authorized for it, and that it isn't administratively disabled — the same three
   questions `CapabilityHost` already answers via `describe()`, `is_enabled()`, and
   `resolves_to()`. The engine's core (workflow model, graph, planner, execution engine) must live
   in `shared/fabric/` to stay pure per ADR-001, but `CapabilityHost` is an orchestrator class —
   importing it would violate the same layering ADR-008 already protects for `CapabilityInvoker`.
2. `CapabilityHost.invoke()` already fails closed with `ApprovalRequired` for any
   `requires_approval=True` capability (ADR-005). A workflow step can invoke such a capability
   indirectly. The engine needed a stance on what happens then.

## Decision

- **`CapabilityIntrospector`** (`shared/fabric/ports/introspection.py`) is a new port whose three
  methods — `describe`, `is_enabled`, `resolves_to` — are copied verbatim from `CapabilityHost`'s
  existing public methods. `CapabilityHost` therefore satisfies it structurally with zero new
  adapter code, exactly the technique ADR-008 established for `CapabilityInvoker`. The
  `Planner` (`shared/fabric/composition/plan.py`) depends only on this port, so it stays inside
  the pure `shared/fabric/composition/` package and never imports the orchestrator.
- **Execution reuses `CapabilityInvoker` unchanged.** The `ExecutionEngine`
  (`shared/fabric/composition/engine.py`) takes an injected `CapabilityInvoker` and calls
  `invoke()` per step — the same port `revenue_integrity.assess_claim` already composes over. In
  the orchestrator's API route, this is `HostCapabilityInvoker` (`app/fabric/adapters.py`), the
  same adapter that composite capability already relies on, chosen specifically because it opens
  a *fresh* `CapabilityHost` with its own DB session per inner call — required because the engine
  runs steps within one batch concurrently via `asyncio.gather`, and one shared `AsyncSession` is
  not safe for concurrent use. The Planner, by contrast, uses the single per-request
  `CapabilityHost` directly (via the `CapabilityIntrospector` port): its three methods are called
  sequentially, and two of them don't touch the request's own session at all.
- **`ApprovalRequired` halts the workflow.** The engine catches it per step, marks that step's
  evidence `approval_required=True`, and stops scheduling any further batch — every step in a
  batch that never ran is recorded as skipped evidence, not silently dropped. This is modeled as a
  completed `WorkflowResult` with `success=False` and `halted_at` set, not a raised exception: the
  same "ran but didn't fully succeed" shape `CapabilityResult` itself already uses. The engine
  implements no approval mechanism of its own — ADR-005's stance, extended rather than duplicated.

## Consequences

**Gained.** A new workflow is data (a `WorkflowDefinition`), not code — no composite class, no new
adapter, no new governance path. `shared/fabric/composition/` stays as pure as the rest of the
fabric core (Pydantic + Protocols only), so it can be hosted the same way `CapabilityRegistry`
already is. Every governance guarantee (authorization, lifecycle, audit, approval) is inherited
automatically because the engine never bypasses `CapabilityHost.invoke()` — it has no code path
that could.

**Given up.** A workflow step that requires approval cannot be resumed mid-workflow the way a
conversational turn can — the whole run stops there, and the caller must re-invoke the gated
capability through the existing conversational route once approved, then decide whether to re-run
the workflow. This mirrors the capability API's own accepted gap (ADR-005) rather than inventing a
different, workflow-shaped one.

## Revisit when

A workflow genuinely needs to pause at an approval-gated step and resume from exactly there rather
than restart. The right fix is almost certainly the same one ADR-005 names for the capability API:
extract the existing interrupt/resume mechanism from its conversation-turn shape, not build a
second, workflow-specific pause.
