# ADR-008: Capability packages import only the fabric; composites get an injected invoker

Date: 2026-07-31 · Status: accepted · Phase: 2

## Context

Phase 2 ships capability families as separate distributions under `services/ai/capabilities/`.
Two tensions:

1. Some capabilities need host-owned services — per-tenant secrets (`SecretResolver`), or the
   ability to invoke *other* capabilities (Revenue Integrity composites). Entry-point discovery
   (`hiva.capabilities`) instantiates with zero arguments, so it cannot supply these.
2. The first principle forbids capabilities calling each other directly, and ADR-006 already
   decided dependencies are validated, not auto-injected: a capability calls a declared dependency
   through the same `CapabilityHost.invoke()` any caller uses. But a package that imported the
   orchestrator's host would couple itself to one host implementation — and create exactly the
   import cycle the layering forbids.

## Decision

- A capability package may import `shared.fabric`, pydantic, httpx and its own code. Never
  `app.*` of any service, never another capability package. Anything cross-service is reached
  over HTTP through the owning service's API (the Claimify precedent).
- Packages whose capabilities need nothing from the host register via entry points, unchanged.
- Packages whose capabilities need host ports declare constructor parameters typed against
  fabric protocols (`SecretResolver`, and for composites the new `CapabilityInvoker` protocol:
  `async (name, payload, ctx, *, version=None) -> CapabilityResult`). The orchestrator registers
  them explicitly in `app/fabric/registry.py`, injecting its real adapters — the one-line-per-
  capability edit Phase 1 documented as the in-repo registration path.
- `CapabilityInvoker` lives in `shared/fabric/ports` beside the other ports. The orchestrator's
  implementation constructs a per-call `CapabilityHost` bound to a fresh audit session, so a
  composite's inner invocations are authorized, lifecycle-checked, audited and published exactly
  like top-level calls. A composite therefore *cannot* bypass governance: it never holds a
  capability object, only the port.

## Consequences

- Composites declare `descriptor.dependencies`; the registry's existing cycle/existence
  validation covers the composition graph for free.
- Inner invocations produce their own audit rows and events, correlated by the shared
  correlation id — a composite run reads as a tree in the audit log, which is the desired
  behavior for an orchestrating buying-center capability (one approval-relevant action per node).
- A second host (a future standalone capability runtime) satisfies the same port; packages don't
  change.
- The port is additive to `shared/fabric/ports` — no existing contract, host code path, or
  registered capability changes shape. Phase 1's "don't edit the core to add a capability" claim
  survives: this is a new port for a new *kind* of capability, reviewed here rather than snuck in.
