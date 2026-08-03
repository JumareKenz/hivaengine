"""
Query request/response models for the state-isolated v2 API.
"""
from typing import Dict, List, Optional, Any
from pydantic import BaseModel, Field
from datetime import datetime


class StateQueryRequest(BaseModel):
    """Request model for state-isolated queries"""
    query: str
    session_id: Optional[str] = None
    include_visualization: bool = True
    include_analytics: bool = True


class Anomaly(BaseModel):
    """Detected anomaly in query results"""
    column: str
    value: Any
    z_score: Optional[float] = None
    description: str


class Trend(BaseModel):
    """Detected trend in query results"""
    column: str
    direction: str  # "increasing", "decreasing", "stable"
    slope: float
    r_squared: float
    description: str


class AnalyticsResult(BaseModel):
    """Analytics computed on query results"""
    anomalies: List[Anomaly] = Field(default_factory=list)
    trends: List[Trend] = Field(default_factory=list)
    summary_stats: Dict[str, Any] = Field(default_factory=dict)


class AuditEntry(BaseModel):
    """Audit log entry for a query"""
    query_id: str
    state_code: str
    timestamp: datetime
    original_query: str
    generated_sql: Optional[str] = None
    isolation_verified: bool = False
    execution_time_ms: Optional[float] = None
    row_count: Optional[int] = None
    auth_method: Optional[str] = None


class StateQueryResponse(BaseModel):
    """Response model for state-isolated queries"""
    success: bool
    state_code: str
    state_name: str
    query_id: str
    data: Optional[List[Dict[str, Any]]] = None
    sql: Optional[str] = None
    summary: Optional[str] = None
    visualization: Optional[Dict[str, Any]] = None
    analytics: Optional[AnalyticsResult] = None
    isolation_verified: bool = False
    row_count: Optional[int] = None
    execution_time_ms: Optional[float] = None
    error: Optional[str] = None
    confidence: Optional[float] = None
    source: Optional[str] = None
