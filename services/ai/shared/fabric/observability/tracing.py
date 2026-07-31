"""
Real OpenTelemetry tracing.

Replaces `shared/tracing.py`, which was 393 lines of hand-rolled trace-id/span-id ContextVars with a
`trace_span` decorator and a JSON log formatter — and zero importers anywhere in the codebase. It was
never wired into a single service's `main.py`. Deleting it rather than extending it is the honest
move: the machinery it reimplemented (context propagation, span lifecycle, W3C traceparent) is
exactly what OpenTelemetry does, but OTel also interoperates with every collector and backend, which
a bespoke implementation never will.

Everything degrades to a no-op when the SDK is absent or no endpoint is configured, so tracing is
opt-in per deployment and never a hard dependency.
"""

import logging
import os
from typing import Any

logger = logging.getLogger("hiva.fabric.tracing")

_configured = False


def configure_tracing(
    service_name: str,
    *,
    endpoint: str | None = None,
    environment: str = "development",
    console: bool = False,
) -> bool:
    """Sets up the tracer provider. Returns whether tracing is actually active.

    `endpoint` is an OTLP/HTTP collector URL. With none configured, spans are not exported — the API
    still works and instrumentation still runs, so adding a collector later needs no code change.
    """
    global _configured
    if _configured:
        return True

    try:
        from opentelemetry import trace
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter
    except ImportError:
        logger.info("OpenTelemetry SDK not installed; tracing disabled.")
        return False

    resource = Resource.create(
        {
            "service.name": service_name,
            "deployment.environment": environment,
            "service.namespace": "hiva",
        }
    )
    provider = TracerProvider(resource=resource)

    endpoint = endpoint or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    if endpoint:
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            # BatchSpanProcessor, not SimpleSpanProcessor: the simple one exports synchronously on
            # every span end, putting a network round trip on the request path — which would make
            # tracing itself a latency and availability risk for the thing it is observing.
            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
            logger.info("Tracing: exporting spans to %s", endpoint)
        except Exception as exc:  # noqa: BLE001 — a bad exporter config must not stop the service.
            logger.warning("Could not configure the OTLP exporter (%s); spans will not be exported.", exc)
    elif console:
        provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
    else:
        logger.info("Tracing: no OTLP endpoint configured; spans are created but not exported.")

    trace.set_tracer_provider(provider)
    _configured = True
    return True


def instrument_fastapi(app: Any, *, excluded_urls: str = "/health,/health/diagnostics,/metrics") -> None:
    """Adds automatic request spans.

    Health and metrics endpoints are excluded because they are polled continuously by Kubernetes and
    Prometheus; tracing them would swamp the trace backend with spans nobody will ever look at, and
    obscure the real traffic.
    """
    try:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    except ImportError:
        return

    try:
        FastAPIInstrumentor.instrument_app(app, excluded_urls=excluded_urls)
        logger.info("Tracing: FastAPI instrumented")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not instrument FastAPI for tracing: %s", exc)


def get_tracer(name: str = "hiva.fabric") -> Any:
    """Returns a tracer, or a no-op one when OTel is absent — so call sites never guard their spans."""
    try:
        from opentelemetry import trace
    except ImportError:
        return _NoOpTracer()
    return trace.get_tracer(name)


class _NoOpSpan:
    def set_attribute(self, *_args, **_kwargs) -> None: ...
    def record_exception(self, *_args, **_kwargs) -> None: ...
    def set_status(self, *_args, **_kwargs) -> None: ...
    def __enter__(self): return self
    def __exit__(self, *_exc) -> bool: return False


class _NoOpTracer:
    def start_as_current_span(self, *_args, **_kwargs) -> _NoOpSpan:
        return _NoOpSpan()
