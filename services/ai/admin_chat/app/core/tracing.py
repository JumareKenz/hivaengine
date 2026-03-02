"""
Query Tracer - Lightweight distributed tracing for end-to-end query visibility.
No external dependencies (OpenTelemetry-compatible structure).
"""
import time
import uuid
import logging
from typing import Optional, Dict, Any, List
from dataclasses import dataclass, field, asdict
from contextlib import contextmanager

logger = logging.getLogger("hiva.tracing")


@dataclass
class Span:
    """A single operation within a trace."""
    trace_id: str
    span_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    parent_span_id: Optional[str] = None
    operation: str = ""
    start_time: float = 0.0
    end_time: float = 0.0
    duration_ms: float = 0.0
    attributes: Dict[str, Any] = field(default_factory=dict)
    status: str = "ok"  # ok, error
    error: Optional[str] = None

    def finish(self):
        self.end_time = time.time()
        self.duration_ms = round((self.end_time - self.start_time) * 1000, 2)


@dataclass
class Trace:
    """Complete trace of a query lifecycle."""
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    query_id: str = ""
    state_code: str = ""
    user_id: str = ""
    spans: List[Span] = field(default_factory=list)
    start_time: float = 0.0
    end_time: float = 0.0
    total_duration_ms: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "query_id": self.query_id,
            "state_code": self.state_code,
            "total_duration_ms": self.total_duration_ms,
            "spans": [asdict(s) for s in self.spans],
        }


class QueryTracer:
    """Creates and manages traces for query processing."""

    def __init__(self, max_traces: int = 1000):
        self._traces: List[Trace] = []
        self._max_traces = max_traces
        self._current_trace: Optional[Trace] = None

    def start_trace(
        self,
        query_id: str = "",
        state_code: str = "",
        user_id: str = "",
    ) -> Trace:
        """Start a new trace for a query."""
        trace = Trace(
            query_id=query_id,
            state_code=state_code,
            user_id=user_id,
            start_time=time.time(),
        )
        self._current_trace = trace
        return trace

    def finish_trace(self, trace: Trace):
        """Complete a trace and store it."""
        trace.end_time = time.time()
        trace.total_duration_ms = round(
            (trace.end_time - trace.start_time) * 1000, 2
        )

        # Store (bounded buffer)
        self._traces.append(trace)
        if len(self._traces) > self._max_traces:
            self._traces = self._traces[-self._max_traces:]

        # Log summary
        span_summary = ", ".join(
            f"{s.operation}={s.duration_ms}ms" for s in trace.spans
        )
        logger.info(
            f"[TRACE] {trace.query_id} state={trace.state_code} "
            f"total={trace.total_duration_ms}ms spans=[{span_summary}]"
        )

    @contextmanager
    def span(self, trace: Trace, operation: str):
        """Context manager for creating a span within a trace."""
        span = Span(
            trace_id=trace.trace_id,
            parent_span_id=trace.spans[-1].span_id if trace.spans else None,
            operation=operation,
            start_time=time.time(),
        )
        try:
            yield span
            span.status = "ok"
        except Exception as e:
            span.status = "error"
            span.error = str(e)
            raise
        finally:
            span.finish()
            trace.spans.append(span)

    def get_recent_traces(
        self,
        state_code: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """Get recent traces, optionally filtered by state."""
        traces = self._traces
        if state_code:
            traces = [t for t in traces if t.state_code == state_code]
        return [t.to_dict() for t in traces[-limit:]]

    def get_slow_queries(self, threshold_ms: float = 500.0) -> List[Dict[str, Any]]:
        """Get traces exceeding latency threshold."""
        return [
            t.to_dict() for t in self._traces
            if t.total_duration_ms > threshold_ms
        ]


# Global singleton
query_tracer = QueryTracer()
