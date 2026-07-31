"""
Observability tests.

The load-bearing claim is correlation: a log line must carry the tenant and correlation id *without
the call site passing them*, because the moment a developer has to remember, some lines will lose
their tenant and an incident becomes unreconstructable. So these tests log through an ordinary
`logger.info(...)` with no extra arguments and assert the ids appear anyway.
"""

import json
import logging

import pytest

from shared.fabric.context import bind_context
from shared.fabric.contracts import CapabilityContext
from shared.fabric.observability import ContextFilter, JsonFormatter, configure_tracing, get_tracer


def render(record: logging.LogRecord) -> dict:
    ContextFilter().filter(record)
    return json.loads(JsonFormatter().format(record))


def make_record(message: str = "something happened", **extra) -> logging.LogRecord:
    record = logging.LogRecord("hiva.test", logging.INFO, "f.py", 1, message, (), None)
    for key, value in extra.items():
        setattr(record, key, value)
    return record


class TestCorrelation:
    def test_a_plain_log_call_picks_up_the_ambient_tenant_and_correlation_id(self):
        """No call-site cooperation required — that is the entire point."""
        ctx = CapabilityContext(tenant_id="org-42", user_id="u1")

        with bind_context(ctx):
            payload = render(make_record())

        assert payload["tenant_id"] == "org-42"
        assert payload["correlation_id"] == ctx.correlation_id

    def test_ids_are_omitted_rather_than_null_when_nothing_is_bound(self):
        """Absent keys keep the log schema honest: a null tenant_id reads as "tenant unknown for a
        tenant-scoped operation", which is a different and alarming claim."""
        payload = render(make_record())

        assert "tenant_id" not in payload
        assert "correlation_id" not in payload

    def test_the_filter_never_raises(self):
        """It runs on every line including error paths, so a failure here would amplify an incident
        rather than report it."""
        record = make_record()

        assert ContextFilter().filter(record) is True


class TestJsonFormatter:
    def test_emits_one_json_object_per_line(self):
        payload = render(make_record("hello"))

        assert payload["message"] == "hello"
        assert payload["level"] == "INFO"
        assert payload["logger"] == "hiva.test"
        assert payload["timestamp"].endswith("+00:00")

    def test_structured_extras_are_included(self):
        payload = render(make_record(capability="data.query", row_count=3))

        assert payload["extra"]["capability"] == "data.query"
        assert payload["extra"]["row_count"] == 3

    def test_secrets_in_extras_are_redacted(self):
        """A log line is as permanent as an audit row in practice, so the same key-name redaction
        applies."""
        payload = render(make_record(api_key="sk-live-123", nested={"password": "hunter2"}))

        assert payload["extra"]["api_key"] == "***redacted***"
        assert payload["extra"]["nested"]["password"] == "***redacted***"

    def test_exceptions_are_captured(self):
        try:
            raise ValueError("boom")
        except ValueError:
            import sys

            record = logging.LogRecord("t", logging.ERROR, "f.py", 1, "failed", (), sys.exc_info())

        payload = render(record)

        assert "ValueError: boom" in payload["exception"]

    def test_output_is_parseable_by_a_log_shipper(self):
        """Promtail parses each line as JSON; an unserializable value would break the whole line."""
        payload = render(make_record(when=object()))

        assert isinstance(payload["extra"]["when"], str)  # coerced via default=str, not dropped


class TestTracing:
    def test_configuring_without_an_endpoint_still_activates_the_api(self):
        """Spans are created but not exported, so adding a collector later is configuration only —
        no code change, and no code path that only runs in production."""
        assert configure_tracing("hiva-test", endpoint=None) is True

    def test_a_tracer_is_always_usable(self):
        """Call sites never guard their spans; a no-op tracer is returned when OTel is absent."""
        with get_tracer("hiva.test").start_as_current_span("unit") as span:
            span.set_attribute("tenant_id", "org-1")

    def test_span_ids_reach_the_log_line_when_a_span_is_active(self):
        configure_tracing("hiva-test")

        with get_tracer("hiva.test").start_as_current_span("work"):
            payload = render(make_record())

        # Only asserted when a real SDK is installed; the no-op tracer produces no span context.
        pytest.importorskip("opentelemetry.sdk")
        assert len(payload["trace_id"]) == 32
        assert len(payload["span_id"]) == 16
