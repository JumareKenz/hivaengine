# Architecture Decision Records — Phase 1, 1.5, and 2

Each record states the decision, the reasoning, and — most importantly — what was **given up** by
making it. A decision recorded without its cost is a decision that cannot be revisited honestly.

| ADR | Decision | Status |
|---|---|---|
| [001](ADR-001-fabric-in-shared.md) | Platform core lives in `shared/fabric/`, not inside the orchestrator | Accepted |
| [002](ADR-002-capability-wraps-connector.md) | `Capability` is a new wider contract; `Connector` is adapted, never replaced | Accepted |
| [003](ADR-003-defer-temporal.md) | Defer Temporal — LangGraph + Postgres checkpoints already satisfy durable execution | Accepted |
| [004](ADR-004-unified-auth-by-adoption.md) | Unified auth means adopting `shared.auth`, not migrating live tenant auth | Accepted |
| [005](ADR-005-approval-gate-fails-closed.md) | The capability API refuses approval-gated capabilities rather than gating them itself | Accepted |
| [006](ADR-006-dependency-validation-not-injection.md) | `dependencies` is validated (existence + cycles), not automatically injected into `execute()` | Accepted |
| [007](ADR-007-platform-admin-no-new-auth.md) | Platform-admin lifecycle reuses existing `shared.auth` role infrastructure — no new auth mechanism | Accepted |
| [008](ADR-008-capability-packages-and-composite-invoker.md) | Capability packages import only the fabric; composites get an injected `CapabilityInvoker` | Accepted |
| [009](ADR-009-capability-domain-taxonomy-and-marketplace-metadata.md) | Closed top-level `domain` taxonomy (additive to free-form `category`) + marketplace metadata fields; dependency graph is generated, not hand-maintained | Accepted |

## Format

Short and specific. Context (what was true), Decision (what was chosen), Consequences (what improved
and what got worse), and where relevant, what would justify revisiting it.
