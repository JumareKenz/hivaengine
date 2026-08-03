"""
Pydantic models for the Universal / Platform API.

These models are used by:
  • POST /api/v2/platform/query      — universal NL-to-SQL query endpoint
  • POST /api/v2/platform/orgs         — org registration (master key)
  • GET  /api/v2/platform/orgs/{id}    — org lookup

They are intentionally separate from StateQueryRequest / StateQueryResponse
so the state-isolated v2 endpoints remain untouched and backward-compatible.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


# ── Request models ────────────────────────────────────────────────────────────

class UniversalQueryRequest(BaseModel):
    """Body for POST /api/v2/platform/query"""
    query: str = Field(..., min_length=1, max_length=2000, description="Natural-language question")
    connection_id: Optional[str] = Field(None, description="Target DB connection UUID (defaults to primary)")
    session_id: Optional[str] = Field(None, description="Conversation session key for multi-turn context")
    narrate: bool = Field(True, description="Include LLM narrative summary in response")
    max_rows: int = Field(1000, ge=1, le=5000, description="Hard cap on rows returned")


class RegisterOrgRequest(BaseModel):
    """Body for POST /api/v2/platform/orgs (master-key gated)"""
    org_name: str = Field(..., min_length=1, max_length=255)
    tier: str = Field("standard", pattern=r"^(standard|enterprise|trial)$")
    contact_email: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None


# ── Response models ───────────────────────────────────────────────────────────

class UniversalQueryResponse(BaseModel):
    """Response for POST /api/v2/platform/query"""
    success: bool
    query_id: Optional[str] = None
    sql_query: Optional[str] = None
    data: Optional[List[Dict[str, Any]]] = None
    data_column_names: Optional[List[str]] = None
    row_count: int = 0
    answer: Optional[str] = None  # narrative summary
    explanation: Optional[str] = None
    confidence: float = 0.0
    execution_ms: int = 0
    error: Optional[str] = None
    source: Optional[str] = None
    intent: Optional[str] = None


class PlatformSchemaResponse(BaseModel):
    """Response for GET /api/v2/platform/schema — the structured schema snapshot
    UniversalNL2SQLEngine already builds internally (org_schema_cache's JSON shape, see
    schema_discovery.py's module docstring), exposed directly instead of only ever being
    rendered into an NL answer or a DDL prompt fragment."""
    success: bool
    connection_id: Optional[str] = None
    db_type: Optional[str] = None
    schema_snapshot: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


class RegisterOrgResponse(BaseModel):
    """Response for POST /api/v2/platform/orgs"""
    org_id: str
    org_name: str
    tier: str
    api_key_raw: str = Field(..., description="Shown once — store securely. SHA-256 hashed server-side.")
    api_key_prefix: str
    created_at: str


class OrgOut(BaseModel):
    """Response for GET /api/v2/platform/orgs/{id}"""
    org_id: str
    org_name: str
    tier: str
    db_conn_limit: int = 3
    created_at: Optional[str] = None


class PlatformConnectionOut(BaseModel):
    """Lightweight connection listing for platform API"""
    connection_id: str
    display_name: str
    db_type: str
    status: str
    is_primary: bool
    last_tested_at: Optional[str] = None


class AddConnectionRequest(BaseModel):
    """Body for POST /api/v2/platform/connections"""
    display_name: str = Field(..., min_length=1, max_length=255)
    db_type: str = Field(..., pattern=r"^(mysql|postgresql|sqlite|mongodb)$")
    host: str = Field(..., min_length=1, max_length=255)
    port: int = Field(..., ge=1, le=65535)
    database_name: str = Field(..., min_length=1, max_length=255)
    username: str = Field(..., min_length=1, max_length=255)
    password: str = Field(..., min_length=1, max_length=1024)
    ssl_mode: str = Field("require", pattern=r"^(disable|require|verify-ca|verify-full)$")
    is_primary: bool = Field(False)
    extra_options: Optional[Dict[str, Any]] = None


class AddConnectionResponse(BaseModel):
    """Response for POST /api/v2/platform/connections"""
    connection_id: str
    display_name: str
    db_type: str
    status: str
    test_passed: bool
    server_version: Optional[str] = None
    tables_count: Optional[int] = None
    message: Optional[str] = None
