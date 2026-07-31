# HIVA Intelligence Fabric — Platform Foundation (Phase 1)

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

---

## Layout

```
shared/fabric/                 the platform core — pure, no web framework, no ORM, no sockets
├── contracts/                 the Capability protocol and its data shapes
├── ports/                     Protocols the core needs satisfied: AuditSink, EventPublisher, SecretResolver
├── registry/                  (name, version) resolution + entry-point plugin discovery
├── context/                   ambient tenant/correlation scope + ASGI correlation middleware
├── observability/             OpenTelemetry tracing + correlated structured logging
├── adapters/                  concrete port implementations (NATS JetStream, Null, Logging)
└── sdk/                       typed async client

orchestrator/app/fabric/       this host's adoption of the fabric
├── connector_capability.py    presents any existing Connector as a Capability
├── claimify.py                wraps chatbot_platform's vetting engine over HTTP
├── adapters.py                Postgres audit sink + encrypted credential resolver
├── host.py                    the one invocation path (authorize, validate, audit, emit)
└── registry.py                what this host serves

orchestrator/app/api/v2/capabilities.py    the HTTP surface (thin — all behaviour is in host.py)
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
| version | `descriptor.version` (semver); registry keyed on `(name, version)` |
| inputs / outputs | `input_model` / `output_model` — Pydantic classes; JSON Schema is *derived* from them |
| permissions | `CapabilityPermissions`: required_roles, mutating, requires_approval, scopes |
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
no clarification loop.

---

## Cross-cutting guarantees

Every invocation goes through `CapabilityHost`, in this order:

1. **Resolve → authorize → validate** — before anything is recorded, so a request that was never
   going to run leaves no `invoked` row implying it did.
2. **Audit `invoked`, then publish `capability.invoked`** — audit first, always. Audit is the durable
   record and may fail the request; events are for reacting and never fail anything.
3. **Execute.**
4. **Audit the outcome, then publish** — on every path, including exceptions.

So an action always has a preceding audit row, and every emitted event has an audit row behind it —
never the reverse.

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

---

## Running and testing

```bash
docker compose up -d nats postgres              # infrastructure
cd services/ai/orchestrator && uvicorn app.main:app --port 8700

cd services/ai/shared      && pytest tests/fabric -v    # 115 tests (NATS tests skip without a broker)
cd services/ai/orchestrator && pytest -v                # 106 tests
```

Configuration is additive and all optional — with none of it set, the service behaves exactly as it
did before Phase 1:

| Variable | Default | Effect |
|---|---|---|
| `NATS_URL` | unset | Event bus. Unset ⇒ events disabled (logged in development) |
| `NATS_STREAM_NAME` | `HIVA_EVENTS` | JetStream stream name |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | Trace export. Unset ⇒ spans created, not exported |
| `LOG_JSON` | `true` | Structured JSON logs |

See `docs/platform/adr/` for the architectural decisions and their trade-offs.
