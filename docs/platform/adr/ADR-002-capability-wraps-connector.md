# ADR-002 — `Capability` wraps `Connector`; it does not replace it

**Status:** Accepted (Phase 1)

## Context

The orchestrator has five working connectors (`universal_sql`, `dhis2`, `documents`, `rest_api`,
`reporting`), each tested and verified end-to-end, driven by graph nodes that are themselves tested
for domain-agnosticism. The new `Capability` contract is wider: it adds metadata, versioning,
declared permissions, health and audit semantics that `Connector` has no notion of.

## Decision

`Capability` is a **new, wider** contract. A single `ConnectorCapability` adapter presents any object
satisfying the existing `Connector` protocol as a `Capability`.

`app/tools/connectors/*` is unchanged, as are `data_agent.py`, `research_agent.py`, `router.py` and
`governance_gate.py`. The graph keeps calling connectors exactly as before; the capability API calls
the same objects through the adapter.

## Consequences

**Gained.** A working, verified system is not disturbed to satisfy an abstraction. The capability
surface was added without a single edit to the code paths currently serving traffic, so reverting the
fabric leaves the orchestrator byte-for-byte as it was.

**Given up.** Two abstractions now coexist for the same underlying objects, which is real cognitive
overhead: a contributor must know that `Connector` is the graph's interface and `Capability` is the
platform's, and that connectors are reached through an adapter from one direction and directly from
the other. There is also a translation seam that can leak — it already did once: `CapabilityContext`
carries the external `org_id` claim while every connector expects the internal tenant UUID, and
copying it through failed deep inside the connector with a misleading error. That is now explicit and
tested, but it is the kind of bug this duplication invites.

## Revisit when

The capability surface has carried real traffic long enough to be trusted, and the graph nodes can be
migrated to resolve capabilities instead of connectors. At that point `Connector` collapses into
`Capability` and the adapter is deleted.
