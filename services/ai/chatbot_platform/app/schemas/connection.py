"""
Pydantic schemas for Org DB Connections API.

Response contract
─────────────────
  List / GET    → OrgConnectionOut
  Create        → CreateConnectionResponse  (wraps OrgConnectionOut)
  Test          → TestResult
  Delete        → 204 No Content

Field masking rules (credentials never returned)
─────────────────────────────────────────────────
  host          → IP: first 2 octets + ".*.*"
                  hostname: first 3 chars + "***." + rest
  database_name → first 3 chars + "***"
  username      → first 3 chars + "***"
  password      → never returned; password_set: true/false instead
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any, Dict, Literal, Optional

from pydantic import BaseModel, Field, field_validator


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
    return (host[:3] + "***") if len(host) > 3 else "***"


def _mask_str(s: str, show: int = 3) -> str:
    if not s:
        return "***"
    return (s[:show] + "***") if len(s) > show else "***"


# ── Request schemas ───────────────────────────────────────────────────────────

class OrgConnectionIn(BaseModel):
    """POST /api/v1/agency/connections — create a new connection."""

    display_name: str = Field(..., min_length=1, max_length=255)
    db_type: Literal["postgresql", "mysql", "mongodb"] = "postgresql"
    # Which product this connection serves. 'is_primary' is unique per (org_id, purpose), not per
    # org — an org may register both a HivaLink analytics DB and a HivaTrace claims DB, each its
    # own primary. Defaults to 'analytics' (today's only real usage: HivaLink/DHIS2-style NL2SQL).
    purpose: Literal["analytics", "vetting"] = "analytics"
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
        for prefix in ("https://", "http://", "mysql://", "postgresql://", "mongodb://"):
            if v.lower().startswith(prefix):
                v = v[len(prefix):]
        return v.rstrip("/")

    @field_validator("database_name", "username", mode="before")
    @classmethod
    def strip_whitespace(cls, v: str) -> str:
        return v.strip() if isinstance(v, str) else v


class OrgConnectionPatch(BaseModel):
    """PATCH /api/v1/agency/connections/{id} — partial update."""

    display_name: Optional[str] = Field(None, min_length=1, max_length=255)
    password: Optional[str] = Field(None, min_length=1)
    ssl_mode: Optional[Literal["disable", "require", "verify-full"]] = None
    ssl_ca_cert: Optional[str] = None
    extra_options: Optional[Dict[str, Any]] = None
    is_primary: Optional[bool] = None


class OrgConnectionTestIn(BaseModel):
    """POST /api/v1/agency/connections/test — test before creating (no ID)."""

    db_type: Literal["postgresql", "mysql", "mongodb"] = "postgresql"
    host: str = Field(..., min_length=1, max_length=512)
    port: int = Field(..., ge=1, le=65535)
    database_name: str = Field(..., min_length=1, max_length=255)
    username: str = Field(..., min_length=1, max_length=255)
    password: str = Field(..., min_length=1)
    ssl_mode: Literal["disable", "require", "verify-full"] = "require"

    @field_validator("host")
    @classmethod
    def host_no_scheme(cls, v: str) -> str:
        for prefix in ("https://", "http://", "mysql://", "postgresql://", "mongodb://"):
            if v.lower().startswith(prefix):
                v = v[len(prefix):]
        return v.rstrip("/")


# ── Response schemas ──────────────────────────────────────────────────────────

class TestResult(BaseModel):
    """Returned by both /test endpoints."""
    success: bool
    latency_ms: int
    db_version: Optional[str] = None
    error: Optional[str] = None
    error_code: Optional[str] = None


class OrgConnectionOut(BaseModel):
    """Connection record returned to callers — credentials masked, never returned."""
    id: uuid.UUID
    org_id: uuid.UUID
    display_name: str
    db_type: str
    purpose: str
    host_masked: str
    port: int
    database_name_masked: str
    username_masked: str
    password_set: bool = True
    ssl_mode: str
    status: str
    is_primary: bool
    last_tested_at: Optional[datetime] = None
    last_test_error: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(
        cls,
        row,
        *,
        decrypted_host: Optional[str] = None,
        decrypted_db: Optional[str] = None,
        decrypted_user: Optional[str] = None,
    ) -> "OrgConnectionOut":
        """
        Build from an OrgDbConnection ORM instance.

        If decrypted_* fields are provided they are masked in the response.
        If not provided (e.g. list view for performance), placeholder masks are used.
        """
        host_masked = _mask_host(decrypted_host) if decrypted_host else "***"
        db_masked = _mask_str(decrypted_db) if decrypted_db else "***"
        user_masked = _mask_str(decrypted_user) if decrypted_user else "***"

        return cls(
            id=row.id,
            org_id=row.org_id,
            display_name=row.display_name,
            db_type=row.db_type,
            purpose=row.purpose,
            host_masked=host_masked,
            port=row.port,
            database_name_masked=db_masked,
            username_masked=user_masked,
            password_set=True,
            ssl_mode=row.ssl_mode,
            status=row.status,
            is_primary=row.is_primary,
            last_tested_at=row.last_tested_at,
            last_test_error=row.last_test_error,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


class CreateConnectionResponse(BaseModel):
    """Response to POST /connections — wraps the connection plus the test result."""
    connection: OrgConnectionOut
    test_result: TestResult
