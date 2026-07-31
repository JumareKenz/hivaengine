# ADR-001 — Platform core lives in `shared/fabric/`

**Status:** Accepted (Phase 1)

## Context

The capability contract must be implementable by services that will never import LangGraph. Two
placements were available: inside the orchestrator (where the only existing precedent, the
`Connector` protocol, already lived), or in `shared/`, the repository's existing cross-service
library convention — already on `sys.path` for the orchestrator via `app/core/bootstrap.py`.

## Decision

The platform core lives in `shared/fabric/` and is **pure**: Pydantic models and Protocols, no web
framework, no ORM, no sockets. Anything touching I/O lives in `shared/fabric/adapters/` or in the
host service.

It is named `fabric`, not `platform`. A package named `platform` shadows the standard library module
of that name whenever pytest runs with `shared/` on `sys.path`, which breaks stdlib `uuid` on import.
This was found by running the test suite, not by reasoning about it.

## Consequences

**Gained.** A capability can be hosted anywhere — inside the orchestrator's LangGraph runtime, behind
a standalone FastAPI service, or called directly from a script — without dragging a host's
dependencies with it. The purity constraint is enforced by the absence of those imports, so it
degrades visibly rather than silently.

**Given up.** A second place to look for code, and a genuine risk that the boundary erodes: the first
time someone adds `from fastapi import ...` to the core, the property is gone and nothing mechanical
will stop them. The `shared/` package is also not pip-installable, so `bootstrap.py`-style `sys.path`
manipulation remains necessary — a real wart this ADR does not fix.

## Revisit when

`shared/` becomes a properly packaged, versioned distribution. At that point `shared.fabric` should
become its own package with its own release cycle, and the `sys.path` bootstrap can go.
