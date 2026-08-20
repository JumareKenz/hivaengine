# HIVA Intelligence Fabric — Platform Foundation (Phase 1 + Phase 1.5 hardening)

The platform layer every HIVA capability plugs into. Claimify, Reporting, Research, NL2SQL and
anything built later are discovered, invoked, authorized, audited and observed **identically** — and
adding a capability never means editing the core.

This document describes what is actually built and running. Where something is deliberately not
implemented, it says so and why.

---

## Why this exists

Before Phase 1, HIVA was four independently-grown FastAPI services glued together with synchronous
HTTP calls. An evidence-based audit of the repository (against code, not the ~70 self-reported status
`.md` files at the repo root, which are unreliable) found:

| Area | State before Phase 1 |
|---|---|
| Authentication | **Three** parallel systems: `shared.auth` RS256 JWT (chatbot_platform + orchestrator only), static/hashed API keys (admin_chat), cookie sessions (super_admin) |
| Event bus | None. Every cross-service call synchronous `httpx`; Celery existed only *inside* chatbot_platform |
| Tracing | `shared/tracing.py`: 393 hand-rolled lines, **zero importers**, never wired into any service |
| Monitoring | Prometheus/Grafana/Loki containers running with **empty** config directories |
| Deployment | Neither `orchestrator` nor `super_admin` was in `docker-compose.yml` |
| Capability abstraction | None anywhere, except the orchestrator's `Connector` protocol |

Phase 1 promotes the orchestrator's proven machinery — real RS256 auth, per-tenant encrypted
credentials, a hash-chained tamper-evident audit log — into a platform layer any service can adopt.

**Phase 1.5** hardened the contract itself, in response to a CTO-level review that checked four
enterprise requirements against the actual code and found them absent: capability dependency
declaration, live lifecycle management (enable/disable/rollback with no redeploy), richer execution
policies (timeout, PHI/GPU/long-running flags), and richer metadata (connector-type constraints,
cost/latency estimates). All four now exist; two — timeout and connector-type matching — got real
enforcement, not just fields. See "What Phase 1.5 added" below.

---

## Layout

```
shared/fabric/                 the platform core — pure, no web framework, no ORM, no sockets
├── contracts/                 the Capability protocol and its data shapes
├── ports/                     Protocols the core needs satisfied: AuditSink, EventPublisher,
│                              SecretResolver, LifecycleStore
├── registry/                  (name, version) resolution, dependency validation, entry-point discovery
├── context/                   ambient tenant/correlation scope + ASGI correlation middleware
├── observability/             OpenTelemetry tracing + correlated structured logging
├── adapters/                  concrete port implementations (NATS JetStream, Null*, Logging)
└── sdk/                       typed async client

orchestrator/app/fabric/       this host's adoption of the fabric
├── connector_capability.py    presents any existing Connector as a Capability
├── hivatrace.py               wraps chatbot_platform's vetting engine over HTTP (public capability
│                              name stays `claimify.vet_claim` — see file docstring)
├── adapters.py                Postgres audit sink, encrypted credential resolver, lifecycle store
├── host.py                    the one invocation path (authorize, lifecycle, validate, audit, emit)
└── registry.py                what this host serves

orchestrator/app/api/v2/capabilities.py    the HTTP surface (thin — all behaviour is in host.py)
orchestrator/app/core/admin_auth.py        platform:admin gate for the lifecycle admin routes
```

Dependencies point **inward only**. Nothing in `app/graph/**` or `app/tools/**` imports
`app/fabric/**`, so removing the fabric leaves the orchestrator exactly as it was.

---

## The Standard Capability Interface

```python
class Capability(Protocol):
    descriptor: ClassVar[CapabilityDescriptor]   # metadata, version, permissions, input/output
    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult
    async def health(self) -> CapabilityHealth
```

| Requirement | Where it lives |
|---|---|
| metadata | `CapabilityDescriptor`: name, title, description, category, tags, owner, stability |
| version | `descriptor.version` (semver); registry keyed on `(name, version)`; multiple versions coexist |
| inputs / outputs | `input_model` / `output_model` — Pydantic classes; JSON Schema is *derived* from them |
| permissions | `CapabilityPermissions`: required_roles, mutating, requires_approval, scopes, `timeout_seconds` (enforced), `requires_phi_access`/`long_running`/`requires_gpu` (declarative only — see below) |
| dependencies | `descriptor.dependencies` — validated for existence + cycles across the whole registry; see "Dependency validation" below |
| connector constraints | `descriptor.supported_connector_types` — enforced against the caller's real connection, not just declared |
| lifecycle | Postgres-backed enable/disable/rollback, platform-admin gated; checked on every invocation |
| execution | `execute()` — always async, always tenant-scoped |
| health | `health()` — tenant-free, so diagnostics needn't impersonate anyone |
| audit events | emitted by the **host**, not the capability |

Two design choices carry most of the weight:

**The descriptor holds the model classes, not hand-written schema.** The host validates payloads
before `execute()` is called, and the schema published to the SDK is generated from the same class
that validates at runtime. They cannot drift, because there is only one definition.

**Permissions are declared as data and enforced by the host.** A capability that forgets to check
permissions is still safe — it never gets the opportunity to skip the check.

---

## Adding a capability

### In this repository

```python
class ForecastCapability:
    descriptor = CapabilityDescriptor(
        name="forecast.timeseries", version="1.0.0",
        title="Forecast a time series", description="...",
        category="forecasting", stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(required_roles=["org_admin"]),
        input_model=ForecastInput, output_model=ForecastOutput,
    )

    async def execute(self, request, ctx): ...
    async def health(self): ...
```

Register it in `orchestrator/app/fabric/registry.py`. That is the only edit.

### In a separate package (no core change at all)

```toml
[project.entry-points."hiva.capabilities"]
forecast = "hiva_forecast.capability:ForecastCapability"
```

Installing the package makes it available; uninstalling removes it. Nothing in `shared/fabric/` or
the orchestrator names it. `shared/tests/fabric/test_discovery.py` proves this by building a real
distribution on disk and letting `importlib.metadata` find it.

---

## Using it

```
GET  /api/v2/capabilities                  catalogue, filtered by the caller's roles
GET  /api/v2/capabilities/{name}           full contract, including input/output JSON Schema
POST /api/v2/capabilities/{name}/invoke    the one uniform invocation path
GET  /api/v2/capabilities/{name}/health    per-capability health
GET  /health                               liveness (cheap, dependency-free)
GET  /health/diagnostics                   every capability's health + aggregate
```

All capability routes require a real RS256 JWT. There is no dev bypass.

```python
async with HivaClient("https://api.hiva.chat", token=jwt) as client:
    result = await client.capability("claimify.vet_claim").invoke({"claim_id": "CLM-1"})
```

The SDK re-raises the server's typed failure as the **same exception class** locally, so
`except PermissionDenied` behaves identically in-process and over the wire.

---

## What runs today

| Capability | Backed by | Stability |
|---|---|---|
| `data.query` | admin_chat's `UniversalNL2SQLEngine` (any SQL/Mongo schema) | beta |
| `data.query_dhis2` | admin_chat's DHIS2 NLQ route | beta |
| `data.query_rest_api` | generic REST connector | experimental |
| `research.query` | chatbot_platform's RAG engine | beta |
| `claimify.vet_claim` | chatbot_platform's `VettingEngine` | beta |

`rest_api` is labelled experimental honestly: its NL→endpoint translation is a single LLM call with
no clarification loop. All five ship with no dependencies declared, no timeout, and enabled by
default (no `capability_states` row) — Phase 1.5 is additive, so none of that changed their
behavior.

---

## What Phase 1.5 added

**Dependency validation** (not auto-injection). `CapabilityDescriptor.dependencies: list[str]`
names other capabilities by (unversioned) name. `CapabilityRegistry.validate_dependencies()` checks
the *complete* registered graph — after explicit registration and entry-point discovery both
finish, since registration order isn't guaranteed — for a missing dependency or a cycle, and raises
`InvalidCapabilityGraph` naming exactly which. `resolution_order()` exposes a topological ordering
for future diagnostics/UI use. Deliberately **not** built: automatic runtime injection of a
dependency's live instance into `execute()`. No capability declares one yet, so guessing a calling
convention now would be speculative — a capability that wants to call a declared dependency does so
through the same `CapabilityHost.invoke()` a top-level caller would use, inheriting the same
authorization/audit/event guarantees rather than a bypass. See ADR-006.

**Timeout, genuinely enforced.** `CapabilityPermissions.timeout_seconds` wraps `execute()` in
`asyncio.wait_for`; a real `TimeoutError` becomes a typed `CapabilityTimeout` (504), audited and
published on the same path as any other execution failure. Verified with a capability that actually
sleeps and checks whether `asyncio` really cancelled it, not a mocked timeout.

**`supported_connector_types`, genuinely enforced.** Auto-populated for connector-backed
capabilities from the wrapped connector's own type — never hand-invented. If the caller's
`connection_id` names a real connection of the wrong kind, the request is rejected as
`InvalidCapabilityInput` (422) before it ever reaches the connector. `cost_estimate_usd` and
`estimated_latency_ms` remain descriptive only — nothing consumes them yet.

**PHI / long-running / GPU flags — declarative only, stated honestly.**
`requires_phi_access`/`long_running`/`requires_gpu` exist and are surfaced in the catalogue, with
**no enforcement**: there is no PHI-clearance role anywhere in `shared.auth` today, and no GPU
scheduler in this platform. Building something that looked enforced but wasn't would be worse than
the honest gap.

**Platform-admin lifecycle: enable / disable / rollback, no redeploy.** Gated on
`shared.auth`'s existing `Roles.PLATFORM_ADMIN` — no new auth mechanism; `UserContext.roles` already
carries the raw JWT `roles` array, and `effective_roles()` already expands `platform:admin` via
`RoleHierarchy` (see ADR-007). State lives in `capability_states` (Postgres, no `tenant_id` column —
this is platform-wide by design), with **no row meaning enabled**, so introducing the table needed
no backfill for the five capabilities that already existed.

```
POST /api/v2/capabilities/{name}/versions/{version}/enable    body: {"reason": "..."}
POST /api/v2/capabilities/{name}/versions/{version}/disable   body: {"reason": "..."}
POST /api/v2/capabilities/{name}/versions/{version}/rollback  body: {"reason": "..."}
```

All three require `platform:admin`; an `org_admin` token gets a real 403. `rollback` is sugar over
`disable` — disabling the bad version is sufficient because unpinned resolution
(`CapabilityRegistry.resolve_among`) picks the best *enabled* version using the same "prefer
stable" tiering `resolve()` always has, restricted to whichever versions the host determines are
actually enabled. **This fallback is real, not aspirational**: it was originally designed as "just
disable it, the registry naturally falls back" and that claim was false as first implemented — the
in-memory registry has no idea disabled state exists (kept pure, no Postgres, per ADR-001), so
disabling the only default version would have simply rejected every unpinned caller. Fixed by
having `CapabilityHost` compute the enabled set (one cheap check in the common case, a bulk query
only when the default happens to be disabled) and hand it to `resolve_among` as plain data — caught
by writing a test that actually invoked two versions through the full host and asserting the
second one really ran, not by reasoning about the design on paper.

Verified end-to-end against real infrastructure: a real `platform:admin` JWT disables a real
capability through the real admin API; a second, fully independent app instance (fresh process,
fresh in-memory registry) still sees it disabled — proving Postgres persistence, not an in-memory
flag; re-enabling restores normal invocation; a real `Connection` row of the wrong `connector_type`
is genuinely rejected.

---

## Cross-cutting guarantees

Every invocation goes through `CapabilityHost`, in this order:

1. **Resolve → authorize → lifecycle (enabled?) → validate** — all before anything is recorded, so
   a request that was never going to run leaves no `invoked` row implying it did. Disabled is
   checked right after authorization and before the approval gate: an operator's kill switch is a
   more fundamental block than ordinary governance state, and an unauthorized caller is refused
   before ever learning whether the capability is disabled.
2. **Audit `invoked`, then publish `capability.invoked`** — audit first, always. Audit is the durable
   record and may fail the request; events are for reacting and never fail anything.
3. **Execute**, wrapped in `asyncio.wait_for` when `timeout_seconds` is declared.
4. **Audit the outcome, then publish** — on every path, including exceptions and timeouts.

So an action always has a preceding audit row, and every emitted event has an audit row behind it —
never the reverse. (Pre-execution rejections — unauthorized, disabled, approval-required, invalid
input — are the exception: none of them produce an audit row at all, by the same "never implies it
ran" logic applied one step earlier.)

**Audit** forwards to the existing hash-chained `audit_events` table (append-only by Postgres grant;
`verify_chain()` detects tampering even via direct DB access). Payloads are key-name redacted before
recording — that table is append-only, so a credential written into it cannot be removed later.

**Events** publish to NATS JetStream (`hiva.events.<type>.<tenant>`). JetStream rather than core NATS
because core NATS is fire-and-forget: a subscriber that is down never learns what it missed.
Publishing never raises — an unreachable broker must not turn a successful invocation into a failure.

**Correlation** — one id ties together the response header, log lines, audit rows, spans and events.
An inbound `X-Correlation-ID` or W3C `traceparent` is adopted rather than replaced.

---

## Deliberately not implemented

- **Temporal.** Durable workflow orchestration is already satisfied by LangGraph +
  `AsyncPostgresSaver`: checkpointed `interrupt()` pauses survive process restart, verified
  end-to-end. See ADR-003.
- **Direct invocation of approval-gated capabilities.** The capability API **fails closed** with a
  pointer to the conversational governance gate that already exists. See ADR-005.
- **Migrating admin_chat's or super_admin's auth.** Phase 1 adopts `shared.auth` for the capability
  surface; migrating live tenant auth is its own change. See ADR-004.
- **A NATS Prometheus target.** NATS' monitoring endpoints are JSON, not Prometheus text; scraping
  them directly would fail every interval. Needs `prometheus-nats-exporter`.
- **Automatic dependency injection.** `dependencies` is validated (existence + cycles), not wired
  into `execute()` automatically. See ADR-006.
- **PHI-clearance or GPU-scheduling enforcement.** The declarative flags exist; nothing checks them.
  Neither a PHI-role vocabulary nor a GPU scheduler exists in this platform yet.
- **Mirroring platform-admin lifecycle actions into the tenant-scoped `audit_events` hash chain.**
  That chain's schema assumes every action belongs to one real tenant; a platform-wide action does
  not. `capability_states.updated_by`/`.reason`/`.updated_at` is the honest, separate record for
  this class of action instead of a sentinel `tenant_id` that would corrupt the `tenants` table.

---

## Running and testing

```bash
docker compose up -d nats postgres              # infrastructure
cd services/ai/orchestrator && uvicorn app.main:app --port 8700

cd services/ai/shared      && pytest tests/fabric -v    # 159 tests (NATS tests skip without a broker)
cd services/ai/orchestrator && pytest -v                # 143 tests (12 require real Postgres)
```

New in Phase 1.5: `alembic upgrade head` must include the two `capability_states` migrations
(schema, then grants) before the lifecycle admin routes will work — additive, no data migration
needed for existing capabilities.

Configuration is additive and all optional — with none of it set, the service behaves exactly as it
did before Phase 1:

| Variable | Default | Effect |
|---|---|---|
| `NATS_URL` | unset | Event bus. Unset ⇒ events disabled (logged in development) |
| `NATS_STREAM_NAME` | `HIVA_EVENTS` | JetStream stream name |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | Trace export. Unset ⇒ spans created, not exported |
| `LOG_JSON` | `true` | Structured JSON logs |

No new configuration was needed for lifecycle management — `PostgresLifecycleStore` uses the same
`DATABASE_URL` every other Postgres-backed adapter does.

See `docs/platform/adr/` for the architectural decisions and their trade-offs.
