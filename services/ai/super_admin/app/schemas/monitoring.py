"""Evaluation/monitoring schemas — Hiva Ask visibility (its own datastore, LibreChat's Mongo,
not chatbot_platform's Postgres) and the automated health-check that turns real conditions
into SystemAlert rows instead of leaving /alerts as a manual-entry-only table."""

from typing import Optional
from pydantic import BaseModel


class HivaAskStats(BaseModel):
    period_days: int
    conversation_count: int
    message_count: int
    empty_response_count: int
    empty_response_rate_pct: Optional[float]
    avg_response_chars: Optional[float]
    note: str


class HealthCheckFinding(BaseModel):
    severity: str
    service: str
    title: str
    message: str
    created: bool
    """False when an unresolved alert for this exact (service, title) already existed —
    the check ran and confirmed the condition, but didn't create a duplicate."""


class HealthCheckResult(BaseModel):
    checked_at: str
    findings: list[HealthCheckFinding]
    healthy: bool
