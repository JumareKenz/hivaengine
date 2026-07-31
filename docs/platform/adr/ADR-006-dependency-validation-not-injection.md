# ADR-006 — Dependency validation, not automatic injection

**Status:** Accepted (Phase 1.5)

## Context

A CTO-level review asked whether a capability could declare `depends_on: [Research, Knowledge,
OCR]` and have the platform "resolve those automatically." No capability in this codebase declares
a dependency on another today.

## Decision

`CapabilityDescriptor.dependencies: list[str]` names other capabilities by (unversioned) name.
`CapabilityRegistry.validate_dependencies()` checks the complete registered graph — after both
explicit registration and entry-point discovery finish, since registration order is not guaranteed
— for a missing dependency or a cycle, and raises `InvalidCapabilityGraph` naming exactly which.
`resolution_order()` exposes a topological ordering.

**Automatic runtime injection of a dependency's live instance into `execute()` is not built.** A
capability that wants to call a declared dependency does so by invoking it through the same
`CapabilityHost.invoke()` a top-level caller would use.

## Consequences

**Gained.** A capability author gets real, fail-at-startup protection against the two mistakes that
actually happen — naming a dependency that doesn't exist, and creating a cycle — without the
platform inventing a calling convention nobody has needed yet. Calling a dependency through
`CapabilityHost.invoke()` means it inherits the exact same authorization, audit, and event
guarantees a top-level call gets; there is no privileged, no-questions-asked internal path a
capability could use to bypass its dependency's own permission model.

**Given up.** "The platform resolves those automatically," read as auto-injection, is not what
shipped. A capability author who declares `dependencies` still has to write the `host.invoke(...)`
call themselves, plumb a `CapabilityHost` reference into their own constructor, and handle whatever
that dependency's contract requires. This is real authoring friction the review's framing implied
wouldn't exist.

## Revisit when

A real capability actually needs to call a declared dependency. At that point the concrete calling
pattern (constructor-injected `CapabilityHost` reference? a narrower `DependencyInvoker` port
scoped to just the declared names?) can be designed against an actual use case instead of a
guess — which is the whole reason this was deferred rather than built speculatively now.
