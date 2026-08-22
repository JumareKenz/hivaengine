"""Billing/margin analytics schemas. Cost and margin figures are always an *estimate* — see
app/api/v1/billing.py's module docstring for why no real per-call infra-cost ledger exists yet."""

from typing import Dict, Optional
from pydantic import BaseModel


class BillingOverview(BaseModel):
    period_days: int
    hius_sold: int
    hius_consumed: int
    revenue_usd: float
    consumption_by_scope: Dict[str, int]
    estimated_cost_per_hiu: float
    estimated_cost_usd: float
    estimated_margin_usd: float
    estimated_margin_pct: Optional[float]


class OrgBillingRow(BaseModel):
    org_id: str
    org_name: str
    hius_sold: int
    hius_consumed: int
    revenue_usd: float
    estimated_cost_usd: float
    estimated_margin_usd: float
    current_balance: int


class CapabilityOrgUsage(BaseModel):
    org_id: str
    org_name: str
    hius_consumed: int
    estimated_spend_usd: float


class CapabilityStats(BaseModel):
    scope: str
    display_name: str
    hius_consumed: int
    estimated_spend_usd: float
    distinct_orgs: int
    top_orgs: list[CapabilityOrgUsage]


class AnswerQualityStats(BaseModel):
    scored_message_count: int
    total_message_count: int
    avg_confidence_score: Optional[float]
    grounded_message_count: int
    grounded_pct: Optional[float]
    satisfaction_ratings_collected: int
    avg_satisfaction_rating: Optional[float]
    note: str
