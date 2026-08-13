from app.core import bootstrap  # noqa: F401, E402 — must run before any `shared.*` import below

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from prometheus_fastapi_instrumentator import Instrumentator

from app.api.v2.analytics import router as analytics_router
from app.api.v2.artifacts import router as artifacts_router
from app.api.v2.capabilities import router as capabilities_router
from app.api.v2.connections import router as connections_router
from app.api.v2.conversations import router as conversations_router
from app.api.v2.dashboard import router as dashboard_router
from app.api.v2.data_uploads import router as data_uploads_router
from app.api.v2.data_uploads import sweep_orphaned_ingestions
from app.api.v2.memories import router as memories_router
from app.api.v2.workflows import router as workflows_router
from app.api.v2.workspaces import router as workspaces_router
from app.core import graph_state as graph_state_module
from app.core.config import settings
from app.fabric.events import build_event_publisher
from app.fabric.registry import get_capability_registry
from app.graph.build import _msgpack_allowlist_for, build_graph, set_orchestrator_graph
from shared.fabric.adapters import JetStreamEventPublisher
from shared.fabric.context import CorrelationIdMiddleware
from shared.fabric.observability import configure_logging, configure_tracing, instrument_fastapi
from shared.middleware.error_handling import register_error_handlers

# Configured at import time, before anything logs. Every line then carries correlation_id/tenant_id/
# trace_id without the call site passing them (shared/fabric/observability/logging.py).
configure_logging(level="DEBUG" if settings.DEBUG else "INFO", json_output=settings.LOG_JSON)
configure_tracing(
    "hiva-orchestrator",
    endpoint=settings.OTEL_EXPORTER_OTLP_ENDPOINT,
    environment=settings.ENVIRONMENT,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # AsyncPostgresSaver.from_conn_string is itself an async context manager wrapping one live
    # connection — held open for the app's whole lifetime here rather than per-request, so
    # checkpoints for paused/in-flight turns survive across requests without reconnecting each
    # time. Connects as hiva_orchestrator_app (settings.CHECKPOINTER_DSN), the same
    # least-privileged runtime role the ORM engine uses — never the migration/owner role — so a
    # compromised app process can't get owner-level table access through this second connection.
    # The checkpoint tables themselves must already exist (see scripts/setup_checkpointer.py);
    # .setup() is deliberately not called here because it issues CREATE TABLE, which that role
    # doesn't have.
    #
    # The msgpack allowlist has to be passed in at construction time, not bolted on after via
    # `.with_allowlist()` — that call turns out to be a no-op against the default serde (see
    # app/graph/build.py's build_graph docstring for why).
    serde = JsonPlusSerializer(allowed_msgpack_modules=_msgpack_allowlist_for(graph_state_module))
    async with AsyncPostgresSaver.from_conn_string(settings.CHECKPOINTER_DSN, serde=serde) as checkpointer:
        set_orchestrator_graph(build_graph(checkpointer))

        # Event bus. Connecting is best-effort by design: an unreachable broker must not stop the
        # service from starting, and publishing degrades to a logged drop (see
        # shared/fabric/adapters/events.py). Held on app.state rather than in a module global so a
        # test can drive the app with its own publisher.
        publisher = build_event_publisher()
        if isinstance(publisher, JetStreamEventPublisher):
            await publisher.connect()
        app.state.event_publisher = publisher

        # Built at startup rather than on first request so a malformed capability fails loudly here,
        # not midway through serving traffic.
        app.state.capability_registry = get_capability_registry()

        # Background upload ingestion (app/api/v2/data_uploads.py) is in-process asyncio.create_task
        # with no durable queue behind it — a dataset left at status="ingesting" here can only mean
        # its background task died with a previous process lifetime (this one, mid-restart). Fail
        # those out explicitly rather than leave them silently stuck forever with nothing left
        # running to ever finish them.
        swept = await sweep_orphaned_ingestions()
        if swept:
            logging.getLogger("hiva.startup").warning(
                "Marked %d dataset(s) failed — stuck in 'ingesting' from a previous process lifetime.", swept
            )

        try:
            yield
        finally:
            if isinstance(publisher, JetStreamEventPublisher):
                await publisher.close()


app = FastAPI(
    title="HIVA Orchestration Service",
    description="Conversation-first agent orchestration layer — Phase A (Data Agent only).",
    version="0.1.0",
    lifespan=lifespan,
)

# RC1 review (docs/platform/RC1-REVIEW.md §1): the capability API (app/api/v2/capabilities.py's
# `_http_error`) already emits this {"code", "message", "details"} shape for every capability
# error — this registers the same shape as the fallback for every other route (conversations,
# connections) and for genuinely unhandled exceptions, so nothing in this service ever answers
# with an unshaped error.
register_error_handlers(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Binds a correlation id for every request (adopting an inbound one, or a W3C traceparent, when
# present) and echoes it back, so a caller reporting a problem can quote an id that matches the
# audit rows, logs and events. Binds no tenant — that comes only from a verified token.
app.add_middleware(CorrelationIdMiddleware)

app.include_router(conversations_router)
app.include_router(connections_router)
app.include_router(capabilities_router)
app.include_router(workflows_router)
app.include_router(memories_router)
app.include_router(analytics_router)
app.include_router(workspaces_router)
app.include_router(artifacts_router)
app.include_router(data_uploads_router)
app.include_router(dashboard_router)

Instrumentator().instrument(app).expose(app)

# Automatic request spans. Health and metrics paths are excluded — Kubernetes and Prometheus poll
# them continuously, and tracing that would swamp the backend with spans nobody will read.
instrument_fastapi(app)


@app.get("/health")
async def health() -> dict:
    """Liveness only — deliberately cheap and dependency-free, so an orchestration platform can use
    it to decide whether to restart this process. For "is anything degraded", see /health/diagnostics."""
    return {"status": "ok", "service": "orchestrator"}


@app.get("/health/diagnostics")
async def diagnostics(request: Request) -> dict:
    """Per-capability health plus an aggregate. Reports DEGRADED when only some capabilities are
    impaired, so an operator can distinguish "one upstream is down" from "everything is down".

    Unauthenticated on purpose, and it must stay that way only as long as it exposes no tenant data:
    it reports capability names and upstream reachability, never a tenant's configuration or data.
    """
    from app.fabric.host import CapabilityHost
    from shared.fabric.adapters import NullEventPublisher

    registry = getattr(request.app.state, "capability_registry", None) or get_capability_registry()
    # No audit sink is needed for a read-only health sweep, and requiring a DB session here would
    # make diagnostics fail exactly when the database is the thing that's broken.
    host = CapabilityHost(registry=registry, audit_sink=None, events=NullEventPublisher())
    return await host.diagnostics()
