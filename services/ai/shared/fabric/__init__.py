"""
HIVA Intelligence Fabric — the platform layer every capability plugs into.

Deliberately a *pure* core: this package imports no web framework, no ORM, and opens no sockets.
That constraint is what lets a capability be hosted anywhere — inside the orchestrator's LangGraph
runtime, behind a standalone FastAPI service, or called directly from a script — without dragging
a host's dependencies along with it. Adapters that do touch I/O (Postgres, NATS, HTTP) live in
`shared.fabric.adapters` or in the host service, never here.

Layering (dependencies point inward only):

    contracts/   <- the Capability protocol + its data shapes. Depends on nothing but Pydantic.
    ports/       <- Protocols the core needs someone else to satisfy (audit, events, secrets).
    registry/    <- resolves a (name, version) to a Capability. Depends on contracts.
    context/     <- ambient tenant/correlation context. Depends on contracts.
    adapters/    <- concrete port implementations (NATS, ...). Depends on ports. Optional imports.
    sdk/         <- typed client for calling capabilities over HTTP.
"""
