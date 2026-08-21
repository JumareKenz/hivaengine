# ADR-012 — Capability-API-native approval via a new `ApprovalStore` port

**Status:** Accepted (Phase 5 — Hivadox enablement, A.6)

## Context

ADR-005 established that `CapabilityHost.invoke()` fails closed for any `requires_approval=True`
capability, refusing it permanently rather than building a second approval mechanism alongside the
conversational graph's real one (a checkpointed LangGraph `interrupt()`). At the time, no
capability set `requires_approval=True`, so nothing was actually blocked — ADR-005's own "Revisit
when" named the trigger: "a capability genuinely needs approval-gated invocation outside a
conversation."

`data.reidentify` (ADR-011, reversing a pseudonymized PHI value) is that capability. Re-identifying
a value is realistically a single, non-conversational admin action — "a compliance officer clicks
reveal on a specific token" — not something that fits a chat-turn-shaped interrupt/resume well, and
it should still require a genuine human decision before it runs.

Before designing a fix, `governance_gate.py` (the conversational path's actual approval code) was
read directly rather than assumed. It calls LangGraph's `interrupt()` itself and never references
`CapabilityHost` at all. This matters: ADR-005's "Revisit when" language ("extracting the
interrupt/resume flow from the conversation-turn shape it is currently tied to") implied the two
paths shared a mechanism that would need to be split apart. They don't. `CapabilityHost.invoke()`
is reached only by the capability API and workflow composition; the conversational graph's mutating
actions never call it. The real gap was simpler than anticipated: the capability-API path had *no*
approval mechanism, of any kind — not that it shared one needing to be decoupled.

## Decision

A new port, `ApprovalStore` (`shared/fabric/ports/approval.py`), mirrors `LifecycleStore`'s
established shape exactly: a narrow Protocol in the fabric core, a real Postgres-backed
implementation in the host (`app/fabric/adapters.py::PostgresApprovalStore`, backed by a new
`capability_approvals` table), and a `NullApprovalStore` default (`shared/fabric/adapters/
approval.py`) for any host that hasn't wired one up.

`CapabilityHost.invoke()`'s approval-gate branch, when it would previously raise `ApprovalRequired`
unconditionally, now calls `self._approvals.create_pending(...)` first:
- `NullApprovalStore.create_pending()` returns `None` → falls back to ADR-005's exact original
  message and behavior, byte-for-byte. An unwired host is unchanged.
- A real store persists a pending record and returns it → `ApprovalRequired` is still raised (same
  202 status, same control-flow signal ADR-005 established), but its `details` now carry a real
  `approval_id` a caller can act on.

Two new `CapabilityHost` methods complete the flow: `decide_approval()` (records a human decision,
authorized against the SAME `required_roles` the capability itself declares — this platform's role
vocabulary has no separate approver-only role, and the conversational flow makes the identical
trade-off already) and `execute_approved()` (runs the capability for real once approved). Both are
new; neither modifies `invoke()`'s non-approval-gated path or the conversational graph's
`interrupt()`/`governance_gate.py` machinery at all.

The execution tail (`_execute_and_record`) is extracted once and shared by both `invoke()` and
`execute_approved()`, so audit/timeout/error handling exists in exactly one place regardless of
which path reached it — the same guarantee ADR-005's "exactly one approval gate" reasoning cares
about, applied to execution rather than to the decision itself.

`POST /api/v2/capabilities/approvals/{approval_id}/decide` (`app/api/v2/capabilities.py`) exposes
this: approving returns both the decided record and the real execution result in one round trip;
rejecting returns the decided record with `result: null`. Distinct from, and does not replace,
`POST /api/v2/conversations/{conversation_id}/messages/{turn_id}/approval`.

## Consequences

**Gained.** The capability API can now complete an approval-gated invocation at all — a real
functional gap ADR-005 explicitly named as accepted, now closed for callers that need it. Every
existing capability, host, and test is unaffected: `NullApprovalStore` is the default, and its
behavior is the pre-A.6 behavior exactly (verified directly —
`tests/test_capability_host.py::TestCapabilityApiNativeApproval::
test_null_approval_store_default_is_unchanged`).

**Given up.** Two genuinely separate approval mechanisms now exist in the system — but, per the
Context section above, they always protected disjoint entry points; this makes that pre-existing
fact structurally visible rather than changing it. There remains no cross-mechanism guarantee (e.g.
a single capability cannot be gated "either way, whichever comes first" today) — a capability's
approval path is determined entirely by which surface invokes it, which is the same constraint that
existed before this change, just now satisfiable on both surfaces instead of only one.

## Revisit when

A capability needs approval that can be granted by someone other than a member of its own
`required_roles` (true separation-of-duties) — the current design deliberately does not build this,
matching the conversational flow's own existing trade-off, but a real compliance requirement for
it would need a new, dedicated approver role this platform's auth vocabulary does not have yet.
