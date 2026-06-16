"""Analytics schemas."""

from typing import Dict, List, Optional
from pydantic import BaseModel


class OverviewStats(BaseModel):
    period_days: int
    total_conversations: int
    total_messages: int
    total_organizations: int
    active_organizations: int
    total_chatbots: int
    active_chatbots: int
    avg_satisfaction: Optional[float]
    avg_response_time_ms: Optional[float]
    channel_breakdown: Dict[str, int]
    state_breakdown: Dict[str, int]


class DailyStats(BaseModel):
    date: str
    conversation_count: int
    message_count: int
    unique_chatbots: int
    avg_response_time_ms: Optional[float]
    channel_breakdown: Dict[str, int]


class TopQuery(BaseModel):
    content: str
    count: int
    avg_confidence: Optional[float]


class ChannelBreakdown(BaseModel):
    channel: str
    conversation_count: int
    message_count: int
    percentage: float


class ResponseTimeStats(BaseModel):
    period_days: int
    avg_retrieval_ms: Optional[float]
    avg_generation_ms: Optional[float]
    p50_total_ms: Optional[float]
    p95_total_ms: Optional[float]
    fast_responses_pct: float
    slow_responses_pct: float


class StateAnalytics(BaseModel):
    state_code: str
    org_count: int
    chatbot_count: int
    conversation_count: int
    message_count: int
