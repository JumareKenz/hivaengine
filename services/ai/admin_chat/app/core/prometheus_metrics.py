"""
Agency-specific Prometheus-compatible metrics.

Extends the existing ``app.core.metrics.MetricsCollector`` framework with
org/connection-level telemetry.

Metrics exported
────────────────
  hiva_chat_query_latency_seconds    histogram  org_id, connection_id, success
  hiva_llm_tokens_used_total         counter    org_id, model, endpoint
  hiva_connection_pool_active        gauge      connection_id
  hiva_connection_pool_max           gauge      (no labels)
  hiva_connections_tested_total      counter    status (success|failure)
  hiva_rate_limit_hits_total         counter    org_id, endpoint

These complement the existing v2 state-level metrics in ``app.core.metrics``.
Both sets are rendered together at ``GET /metrics``.

Usage
─────
  from app.core.prometheus_metrics import agency_metrics

  # Record chat pipeline latency:
  agency_metrics.record_chat_query(
      org_id="org-uuid",
      connection_id="conn-uuid",
      success=True,
      latency_seconds=1.23,
  )

  # Record LLM tokens (from Groq response.usage):
  agency_metrics.record_llm_tokens(
      org_id="org-uuid",
      model="openai/gpt-oss-20b",
      endpoint="chat",
      tokens=350,
  )

  # Reflect pool registry changes:
  agency_metrics.set_pool_active(connection_id="conn-uuid", active=True)
  agency_metrics.set_pool_max(max_pools=15)

  # Rate-limit hit:
  agency_metrics.record_rate_limit_hit(org_id="org-uuid", endpoint="chat")
"""

from __future__ import annotations

from app.core.metrics import Counter, Gauge, Histogram


class AgencyMetricsCollector:
    """
    Central registry for org/agency-level Prometheus metrics.

    Uses the same custom Counter/Gauge/Histogram classes as the existing
    MetricsCollector so all metrics render with the same text format.
    """

    def __init__(self) -> None:
        self.chat_query_latency = Histogram(
            "hiva_chat_query_latency_seconds",
            "End-to-end chat query pipeline latency in seconds",
            labels=["org_id", "connection_id", "success"],
            buckets=(0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, float("inf")),
        )

        self.llm_tokens_used_total = Counter(
            "hiva_llm_tokens_used_total",
            "Total LLM tokens consumed (prompt + completion)",
            labels=["org_id", "model", "endpoint"],
        )

        self.connection_pool_active = Gauge(
            "hiva_connection_pool_active",
            "Number of connection IDs currently in the pool registry",
            labels=["connection_id"],
        )

        self.connection_pool_max = Gauge(
            "hiva_connection_pool_max",
            "Maximum allowed active pools across all orgs",
        )

        self.connections_tested_total = Counter(
            "hiva_connections_tested_total",
            "Total background health checks run",
            labels=["status"],
        )

        self.rate_limit_hits_total = Counter(
            "hiva_rate_limit_hits_total",
            "Total requests rejected by per-org rate limiter",
            labels=["org_id", "endpoint"],
        )

        self._all = [
            self.chat_query_latency,
            self.llm_tokens_used_total,
            self.connection_pool_active,
            self.connection_pool_max,
            self.connections_tested_total,
            self.rate_limit_hits_total,
        ]

    # ── Convenience record methods ─────────────────────────────────────────────

    def record_chat_query(
        self,
        org_id: str,
        connection_id: str,
        success: bool,
        latency_seconds: float,
    ) -> None:
        self.chat_query_latency.labels(
            org_id=org_id,
            connection_id=connection_id,
            success=str(success).lower(),
        ).observe(latency_seconds)

    def record_llm_tokens(
        self,
        org_id: str,
        model: str,
        endpoint: str,
        tokens: int,
    ) -> None:
        self.llm_tokens_used_total.labels(
            org_id=org_id,
            model=model,
            endpoint=endpoint,
        ).inc(tokens)

    def set_pool_active(self, connection_id: str, active: bool) -> None:
        val = 1.0 if active else 0.0
        self.connection_pool_active.labels(connection_id=connection_id).set(val)

    def set_pool_max(self, max_pools: int) -> None:
        self.connection_pool_max.set(float(max_pools))

    def record_rate_limit_hit(self, org_id: str, endpoint: str) -> None:
        self.rate_limit_hits_total.labels(
            org_id=org_id,
            endpoint=endpoint,
        ).inc()

    def to_prometheus(self) -> str:
        """Render all agency metrics in Prometheus text exposition format."""
        sections = [m.to_prometheus() for m in self._all]
        return "\n\n".join(s for s in sections if s.strip())


# Module-level singleton
agency_metrics = AgencyMetricsCollector()
