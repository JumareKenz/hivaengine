"""
Lightweight metrics collector - Prometheus-compatible interface.
In-process counters, gauges, and histograms without external dependencies.
Exposes /metrics endpoint in Prometheus text format.
"""
import time
import math
import threading
from typing import Dict, List, Optional, Tuple
from collections import defaultdict


class Counter:
    """Monotonically increasing counter."""

    def __init__(self, name: str, description: str, labels: Optional[List[str]] = None):
        self.name = name
        self.description = description
        self.label_names = labels or []
        self._values: Dict[Tuple, float] = defaultdict(float)
        self._lock = threading.Lock()

    def labels(self, **kwargs) -> "CounterInstance":
        key = tuple(kwargs.get(l, "") for l in self.label_names)
        return CounterInstance(self, key)

    def inc(self, amount: float = 1.0, labels: Optional[Tuple] = None):
        with self._lock:
            self._values[labels or ()] += amount

    def get(self, labels: Optional[Tuple] = None) -> float:
        return self._values.get(labels or (), 0.0)

    def to_prometheus(self) -> str:
        lines = [f"# HELP {self.name} {self.description}", f"# TYPE {self.name} counter"]
        for label_vals, value in self._values.items():
            label_str = self._format_labels(label_vals)
            lines.append(f"{self.name}{label_str} {value}")
        return "\n".join(lines)

    def _format_labels(self, label_vals: Tuple) -> str:
        if not self.label_names or not label_vals:
            return ""
        pairs = [f'{n}="{v}"' for n, v in zip(self.label_names, label_vals)]
        return "{" + ",".join(pairs) + "}"


class CounterInstance:
    def __init__(self, counter: Counter, key: Tuple):
        self._counter = counter
        self._key = key

    def inc(self, amount: float = 1.0):
        self._counter.inc(amount, self._key)


class Gauge:
    """Value that can go up and down."""

    def __init__(self, name: str, description: str, labels: Optional[List[str]] = None):
        self.name = name
        self.description = description
        self.label_names = labels or []
        self._values: Dict[Tuple, float] = defaultdict(float)
        self._lock = threading.Lock()

    def labels(self, **kwargs) -> "GaugeInstance":
        key = tuple(kwargs.get(l, "") for l in self.label_names)
        return GaugeInstance(self, key)

    def set(self, value: float, labels: Optional[Tuple] = None):
        with self._lock:
            self._values[labels or ()] = value

    def inc(self, amount: float = 1.0, labels: Optional[Tuple] = None):
        with self._lock:
            self._values[labels or ()] += amount

    def dec(self, amount: float = 1.0, labels: Optional[Tuple] = None):
        with self._lock:
            self._values[labels or ()] -= amount

    def get(self, labels: Optional[Tuple] = None) -> float:
        return self._values.get(labels or (), 0.0)

    def to_prometheus(self) -> str:
        lines = [f"# HELP {self.name} {self.description}", f"# TYPE {self.name} gauge"]
        for label_vals, value in self._values.items():
            label_str = self._format_labels(label_vals)
            lines.append(f"{self.name}{label_str} {value}")
        return "\n".join(lines)

    def _format_labels(self, label_vals: Tuple) -> str:
        if not self.label_names or not label_vals:
            return ""
        pairs = [f'{n}="{v}"' for n, v in zip(self.label_names, label_vals)]
        return "{" + ",".join(pairs) + "}"


class GaugeInstance:
    def __init__(self, gauge: Gauge, key: Tuple):
        self._gauge = gauge
        self._key = key

    def set(self, value: float):
        self._gauge.set(value, self._key)

    def inc(self, amount: float = 1.0):
        self._gauge.inc(amount, self._key)

    def dec(self, amount: float = 1.0):
        self._gauge.dec(amount, self._key)


class Histogram:
    """Tracks distribution of values with configurable buckets."""

    DEFAULT_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, float("inf"))

    def __init__(
        self,
        name: str,
        description: str,
        labels: Optional[List[str]] = None,
        buckets: Optional[Tuple[float, ...]] = None,
    ):
        self.name = name
        self.description = description
        self.label_names = labels or []
        self.buckets = buckets or self.DEFAULT_BUCKETS
        self._counts: Dict[Tuple, Dict[float, int]] = {}
        self._sums: Dict[Tuple, float] = defaultdict(float)
        self._totals: Dict[Tuple, int] = defaultdict(int)
        self._lock = threading.Lock()

    def labels(self, **kwargs) -> "HistogramInstance":
        key = tuple(kwargs.get(l, "") for l in self.label_names)
        return HistogramInstance(self, key)

    def observe(self, value: float, labels: Optional[Tuple] = None):
        key = labels or ()
        with self._lock:
            if key not in self._counts:
                self._counts[key] = {b: 0 for b in self.buckets}
            for bucket in self.buckets:
                if value <= bucket:
                    self._counts[key][bucket] += 1
            self._sums[key] += value
            self._totals[key] += 1

    def get_percentile(self, percentile: float, labels: Optional[Tuple] = None) -> float:
        """Approximate percentile from histogram buckets."""
        key = labels or ()
        if key not in self._counts or self._totals[key] == 0:
            return 0.0
        target = self._totals[key] * percentile
        cumulative = 0
        prev_bucket = 0.0
        for bucket in sorted(b for b in self.buckets if b != float("inf")):
            cumulative += self._counts[key].get(bucket, 0) - sum(
                self._counts[key].get(b, 0) for b in self.buckets if b < bucket
            )
            if cumulative >= target:
                return bucket
            prev_bucket = bucket
        return prev_bucket

    def to_prometheus(self) -> str:
        lines = [f"# HELP {self.name} {self.description}", f"# TYPE {self.name} histogram"]
        for label_vals in self._counts:
            label_str = self._format_labels(label_vals)
            for bucket, count in sorted(self._counts[label_vals].items()):
                le = "+Inf" if bucket == float("inf") else str(bucket)
                lines.append(f'{self.name}_bucket{{le="{le}",{label_str.strip("{}")}}} {count}')
            lines.append(f"{self.name}_sum{label_str} {self._sums[label_vals]}")
            lines.append(f"{self.name}_count{label_str} {self._totals[label_vals]}")
        return "\n".join(lines)

    def _format_labels(self, label_vals: Tuple) -> str:
        if not self.label_names or not label_vals:
            return ""
        pairs = [f'{n}="{v}"' for n, v in zip(self.label_names, label_vals)]
        return "{" + ",".join(pairs) + "}"


class HistogramInstance:
    def __init__(self, histogram: Histogram, key: Tuple):
        self._histogram = histogram
        self._key = key

    def observe(self, value: float):
        self._histogram.observe(value, self._key)


class MetricsCollector:
    """Central metrics registry for the admin chat service."""

    def __init__(self):
        self.query_latency = Histogram(
            "hiva_query_duration_seconds",
            "Query processing latency",
            ["state", "status", "degradation_level"],
        )
        self.queries_total = Counter(
            "hiva_queries_total",
            "Total queries processed",
            ["state", "status"],
        )
        self.security_events = Counter(
            "hiva_security_events_total",
            "Security-related events",
            ["event_type", "severity", "state"],
        )
        self.groq_calls = Counter(
            "hiva_groq_calls_total",
            "Groq API calls",
            ["model", "status"],
        )
        self.circuit_breaker_state = Gauge(
            "hiva_circuit_breaker_state",
            "Circuit breaker state (0=closed, 1=half-open, 2=open)",
            ["service"],
        )
        self.active_queries = Gauge(
            "hiva_active_queries",
            "Currently processing queries",
            ["state"],
        )
        self.isolation_enforcements = Counter(
            "hiva_isolation_enforcements_total",
            "Isolation guard actions",
            ["action"],  # verified, injected, blocked
        )

        self._all_metrics = [
            self.query_latency,
            self.queries_total,
            self.security_events,
            self.groq_calls,
            self.circuit_breaker_state,
            self.active_queries,
            self.isolation_enforcements,
        ]

    def record_query(
        self,
        state: str,
        status: str,
        duration_seconds: float,
        degradation_level: int = 0,
    ):
        """Record a completed query."""
        self.query_latency.labels(
            state=state, status=status, degradation_level=str(degradation_level)
        ).observe(duration_seconds)
        self.queries_total.labels(state=state, status=status).inc()

    def record_security_event(self, event_type: str, severity: str, state: str = ""):
        self.security_events.labels(
            event_type=event_type, severity=severity, state=state
        ).inc()

    def to_prometheus(self) -> str:
        """Render all metrics in Prometheus text exposition format."""
        sections = [m.to_prometheus() for m in self._all_metrics]
        return "\n\n".join(s for s in sections if s.strip())


# Global singleton
metrics = MetricsCollector()
