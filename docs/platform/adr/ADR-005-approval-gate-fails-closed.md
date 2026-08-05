# ADR-005 — The capability API refuses approval-gated capabilities

**Status:** Superseded in part by ADR-012 (Phase 5, A.6) — see the update below. The original
decision and reasoning are preserved unchanged; ADR-012 is the record of how the gap this ADR's
own "Revisit when" section named was actually closed.

## Context

`CapabilityPermissions.requires_approval` declares that a capability must not execute without a human
decision. The orchestrator already has a real approval mechanism: a checkpointed LangGraph
`interrupt()` driven through the conversation endpoints, whose pause survives process restart and
which has been verified end-to-end including a real external side effect.

The capability API needed to decide what to do when such a capability is invoked directly.

## Decision

`CapabilityHost.invoke` **fails closed**: it raises `ApprovalRequired` (HTTP 202) with a message
naming the conversational route, and never executes the capability.

The capability surface implements no approval mechanism of its own.

## Consequences

**Gained.** There is exactly one approval gate in the system. A second, subtly different
implementation is the mechanism by which a gated action eventually runs ungated — the two drift, one
gets a fix the other doesn't, and the weaker path becomes the one that matters. Refusing is also
safe by default: a capability author who marks something `requires_approval=True` gets refusal, not
silent execution, even if the host has no gate at all.

**Given up.** Approval-gated capabilities are simply not invocable through the capability API, which
is a real functional gap, not merely a stylistic choice. A caller wanting to send an approval-gated
email must use the conversational endpoints — a different shape of API, with conversation and turn
ids — so the "every capability is callable the same way" property has an explicit exception. No
registered capability currently sets `requires_approval=True`, so nothing is blocked today, but the
first one to need it will hit this.

## Revisit when

A capability genuinely needs approval-gated invocation outside a conversation. The right fix is to
make the existing gate reachable from the capability API — not to build a second one — which likely
means extracting the interrupt/resume flow from the conversation-turn shape it is currently tied to.

## Update (ADR-012, Phase 5 A.6)

`data.reidentify` (PHI de-identification, ADR-011) became the first capability to need exactly
this. Extracting the LangGraph interrupt/resume flow itself turned out not to be necessary: reading
`governance_gate.py` directly showed it calls LangGraph's `interrupt()` on its own, with zero
reference to `CapabilityHost` — the conversational path's approval mechanism was never reachable
from `invoke()` in the first place, so there was nothing to extract. The actual gap was narrower
than either this ADR or the fix considered here anticipated: the capability API had no approval
mechanism of *any* kind, not that it shared a mechanism needing to be split.

ADR-012 adds a new `ApprovalStore` port (mirroring `LifecycleStore`'s shape exactly) and a real
Postgres-backed implementation. This is deliberately still "no second gate" in the sense this ADR's
Decision cares about: it does not compete with or duplicate the conversational path for the *same*
action — it is the first, and only, mechanism for a *different* entry point (direct capability
invocation) that had none. `CapabilityHost.invoke()` still fails closed by default (an unwired host
gets byte-for-byte the original behavior via `NullApprovalStore`); a host that wires a real
`ApprovalStore` gains a genuine way to complete the gate instead of being permanently refused. See
`docs/platform/adr/ADR-011-phi-deidentification-choke-point.md` and
`shared/fabric/ports/approval.py` for the full design.
