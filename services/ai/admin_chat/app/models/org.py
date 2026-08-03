"""
Pydantic models for the Org DB Connections API.

Frontend contract (must match exactly)
───────────────────────────────────────
  • List / GET responses return ``OrgConnectionOut`` – masked, no credentials.
  • Create returns  ``CreateConnectionResponse`` wrapping ``OrgConnectionOut``.
  • Test   returns  ``TestResult``.
  • Schema returns  ``SchemaResponse``.

Field masking rules
───────────────────
  host            → IP: first 2 octets + ".*.*"
                    hostname: first 3 chars + "***." + remainder
  database_name   → first 3 chars + "***"
  username        → first 3 chars + "***"
  password        → never returned; ``password_set: true/false`` instead
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


# ── Masking helpers ───────────────────────────────────────────────────────────

_IPV4_RE = re.compile(r"^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$")


def _mask_host(host: str) -> str:
    m = _IPV4_RE.match(host)
    if m:
        return f"{m.group(1)}.{m.group(2)}.*.*"
    parts = host.split(".")
    if len(parts) >= 2:
        first = parts[0]
        masked = (first[:3] + "***") if len(first) > 3 else (first[0] + "***")
        return ".".join([masked] + parts[1:])
    return host[:3] + "***" if len(host) > 3 else "***"


def _mask_str(s: str, show: int = 3) -> str:
    if not s:
        return "***"
    return (s[:show] + "***") if len(s) > show else "***"


# ── Request models ────────────────────────────────────────────────────────────

class OrgConnectionIn(BaseModel):
    """Body for POST /api/v1/agency/connections (create)."""

    display_name: str = Field(..., min_length=1, max_length=255)
    db_type: Literal["mysql", "postgresql", "mssql", "mongodb"] = "mysql"
    host: str = Field(..., min_length=1, max_length=512)
    port: int = Field(..., ge=1, le=65535)
    database_name: str = Field(..., min_length=1, max_length=255)
    username: str = Field(..., min_length=1, max_length=255)
    password: str = Field(..., min_length=1)
    ssl_mode: Literal["disable", "require", "verify-full"] = "require"
    ssl_ca_cert: Optional[str] = None
    extra_options: Optional[Dict[str, Any]] = None
    is_primary: bool = False

    @field_validator("host")
    @classmethod
    def host_no_scheme(cls, v: str) -> str:
        """Strip any accidentally included scheme prefix."""
        for prefix in (
            "https://", "http://", "mysql://", "postgresql://",
            "mongodb+srv://", "mongodb://",
        ):
            if v.lower().startswith(prefix):
                v = v[len(prefix):]
        return v.rstrip("/")

    @field_validator("database_name", "username", mode="before")
    @classmethod
    def strip_whitespace(cls, v: str) -> str:
        return v.strip() if isinstance(v, str) else v


class OrgConnectionPatch(BaseModel):
    """Body for PATCH /api/v1/agency/connections/:id – all fields optional."""

    display_name: Optional[str] = Field(None, min_length=1, max_length=255)
    password: Optional[str] = Field(None, min_length=1)
    ssl_mode: Optional[Literal["disable", "require", "verify-full"]] = None
    ssl_ca_cert: Optional[str] = None
    extra_options: Optional[Dict[str, Any]] = None
    is_primary: Optional[bool] = None


class OrgConnectionTestIn(BaseModel):
    """Body for POST /api/v1/agency/connections/test (test before create, no ID)."""

    db_type: Literal["mysql", "postgresql", "mssql", "mongodb"] = "mysql"
    host: str = Field(..., min_length=1, max_length=512)
    port: int = Field(..., ge=1, le=65535)
    database_name: str = Field(..., min_length=1, max_length=255)
    username: str = Field(..., min_length=1, max_length=255)
    password: str = Field(..., min_length=1)
    ssl_mode: Literal["disable", "require", "verify-full"] = "require"

    @field_validator("host")
    @classmethod
    def host_no_scheme(cls, v: str) -> str:
        for prefix in (
            "https://", "http://", "mysql://", "postgresql://",
            "mongodb+srv://", "mongodb://",
        ):
            if v.lower().startswith(prefix):
                v = v[len(prefix):]
        return v.rstrip("/")


class InsightGenerateIn(BaseModel):
    """Body for POST /api/v1/agency/insights/generate."""

    connection_id: Optional[str] = None  # defaults to org primary
    insight_type: Literal[
        "monthly_summary",
        "top_diagnoses",
        "claims_trend",
        "facility_performance",
        "anomaly_detection",
        "custom_aggregation",
    ] = "monthly_summary"
    period: Optional[Dict[str, str]] = None   # {"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}
    dimensions: Optional[List[str]] = None
    format: Literal["narrative", "table", "chart_data"] = "narrative"


# ── Response models ───────────────────────────────────────────────────────────

class OrgConnectionOut(BaseModel):
    """
    Masked connection record returned in all list / get / create responses.
    NEVER contains raw host, database_name, username, or password.
    """

    id: str
    display_name: str
    db_type: str
    host_masked: str
    port: int
    database_name_masked: str
    username_masked: str
    password_set: bool
    ssl_mode: str
    is_primary: bool
    status: str
    last_tested_at: Optional[datetime]
    last_test_error: Optional[str]
    schema_snapshot_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_row(
        cls,
        row: Dict[str, Any],
        *,
        decrypted_host: str = "",
        decrypted_db: str = "",
        decrypted_user: str = "",
    ) -> "OrgConnectionOut":
        """
        Build a masked response from a raw DB row.
        Pass decrypted values only when available; if empty, masking still works
        (uses placeholder masks).
        """
        return cls(
            id=str(row["id"]),
            display_name=row["display_name"],
            db_type=row["db_type"],
            host_masked=_mask_host(decrypted_host) if decrypted_host else "***.***.***",
            port=row["port"],
            database_name_masked=(
                _mask_str(decrypted_db) if decrypted_db else "***"
            ),
            username_masked=(
                _mask_str(decrypted_user) if decrypted_user else "***"
            ),
            password_set=bool(row.get("encrypted_password")),
            ssl_mode=row.get("ssl_mode", "require"),
            is_primary=bool(row.get("is_primary", False)),
            status=row.get("status", "unknown"),
            last_tested_at=row.get("last_tested_at"),
            last_test_error=row.get("last_test_error"),
            schema_snapshot_at=row.get("schema_snapshot_at"),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    model_config = {"from_attributes": True}


class CreateConnectionResponse(BaseModel):
    """Wrapper returned by POST /api/v1/agency/connections."""
    connection: OrgConnectionOut


class TestResult(BaseModel):
    """Returned by all /test endpoints."""
    success: bool
    latency_ms: Optional[int] = None
    message: str
    server_version: Optional[str] = None
    tables_count: Optional[int] = None


class SchemaResponse(BaseModel):
    """Returned by GET /api/v1/agency/connections/:id/schema."""
    connection_id: str
    schema_data: Optional[Dict[str, Any]] = None  # 'schema' shadows BaseModel attr; frontend maps this
    cached: bool
    captured_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None

    model_config = {"populate_by_name": True}


class InsightResponse(BaseModel):
    """Returned by POST /api/v1/agency/insights/generate."""
    insight_id: str
    insight_type: str
    narrative: Optional[str] = None
    key_metrics: Optional[Dict[str, Any]] = None
    generated_at: datetime
    execution_ms: int
