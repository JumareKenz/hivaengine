# ADR-003 — Defer Temporal

**Status:** Accepted (Phase 1)

## Context

The Phase 1 brief named Temporal as the recommended technology for durable workflow orchestration,
alongside a standing instruction to introduce a new framework only when the existing stack cannot
satisfy a clearly documented requirement, and to justify every new dependency.

The orchestrator already has durable, resumable execution:

- LangGraph's `interrupt()` creates a genuine checkpointed pause, persisted by `AsyncPostgresSaver`
  to the same Postgres cluster as everything else.
- A paused turn survives a full process restart and resumes correctly — verified end-to-end, not
  assumed from documentation.
- The approval flow built on it (`POST /api/v2/conversations/{id}/messages/{turn_id}/approval`) has
  been exercised against real infrastructure, including a real external side effect.

So the requirement Temporal would address is already met, by machinery that is running and proven.

## Decision

**Do not adopt Temporal in Phase 1.**

Durable execution continues to be provided by LangGraph + `AsyncPostgresSaver`.

## Consequences

**Gained.** No second durable-execution engine — Temporal means a server, a worker pool, its own
programming model, its own failure modes, and a second place where "what is this workflow doing right
now" must be answered. No team learning curve for a capability set that does not yet need it. Phase 1
ships without speculative infrastructure.

**Given up.** Temporal is genuinely better at things HIVA does not do yet: multi-service sagas with
compensation, workflows running for days or weeks, retry policies expressed declaratively rather than
in code, and a purpose-built UI for inspecting in-flight executions. LangGraph's checkpointing is
scoped to one graph in one service; it is not a general distributed-transaction coordinator, and
pretending otherwise later would be worse than adopting Temporal now.

**Also accepted:** the current approval flow supports exactly one pending action per turn (documented
as a known limitation in `run_resume_stream`). Temporal would not have this constraint.

## Revisit when

Any of the following becomes real, at which point Temporal stops being speculative:

- A capability needs a multi-service saga with compensating actions on failure.
- A workflow legitimately runs longer than a request lifecycle — days, or awaiting an external event.
- The Workflow capability named in the product vision is actually scheduled for build.
- A single turn needs more than one approval gate.

The fabric is designed so this is not a rewrite: `Capability` says nothing about *how* a capability
executes, so a Temporal-backed host would satisfy the same contract. That is precisely why deferring
is safe.
