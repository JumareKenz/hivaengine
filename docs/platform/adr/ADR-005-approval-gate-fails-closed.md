# ADR-005 — The capability API refuses approval-gated capabilities

**Status:** Accepted (Phase 1)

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
