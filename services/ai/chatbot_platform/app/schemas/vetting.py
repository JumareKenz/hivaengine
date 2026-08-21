"""
Pydantic schemas for vetting service.

Request and response models for the /api/v1/vetting/claim endpoint.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


# ────────────────────────────────────────────────────────────────────────────
# Request Models
# ────────────────────────────────────────────────────────────────────────────


class VettingOptions(BaseModel):
    """Configuration options for vetting checks."""

    include_ai_recommendation: bool = Field(
        default=True,
        description="Generate AI-powered recommendation (requires AWS Bedrock access)",
    )

    checks: Optional[List[str]] = Field(
        default=None,
        description="List of checks to run: 'price', 'dosage', 'eligibility', 'drug_flags'. "
                    "If None, runs all checks.",
    )

    @field_validator("checks")
    @classmethod
    def validate_checks(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        """Validate check names."""
        if v is None:
            return v

        valid_checks = {"price", "dosage", "eligibility", "drug_flags"}
        invalid = [c for c in v if c not in valid_checks]

        if invalid:
            raise ValueError(f"Invalid check names: {invalid}. Valid: {valid_checks}")

        return v


class VetClaimRequest(BaseModel):
    """Request body for POST /api/v1/vetting/claim."""

    claim_id: str = Field(
        ...,
        description="Claim identifier from HIP/claims system",
        min_length=1,
        max_length=100,
    )

    org_id: Optional[UUID] = Field(
        None,
        description="Organization ID (optional — inferred from API key if omitted)",
    )

    connection_id: Optional[UUID] = Field(
        None,
        description="Explicit database connection ID (optional — uses primary connection if omitted)",
    )

    options: VettingOptions = Field(
        default_factory=VettingOptions,
        description="Vetting configuration options",
    )

    @field_validator("claim_id")
    @classmethod
    def sanitize_claim_id(cls, v: str) -> str:
        """Sanitize claim_id to prevent SQL injection."""
        # Allow alphanumeric, hyphens, underscores only
        cleaned = "".join(c for c in v if c.isalnum() or c in ["-", "_"])

        if not cleaned or cleaned != v:
            raise ValueError(
                "claim_id must contain only alphanumeric characters, hyphens, and underscores"
            )

        return v


# ────────────────────────────────────────────────────────────────────────────
# Response Models
# ────────────────────────────────────────────────────────────────────────────


class CheckResultSchema(BaseModel):
    """Individual vetting check result."""

    check_name: str = Field(..., description="Check identifier (e.g., 'price_comparison')")
    status: str = Field(..., description="PASS | QUERY | FAIL")
    reason: str = Field(..., description="Human-readable explanation with interpolated values")
    submitted_value: Optional[Any] = Field(None, description="Value submitted in claim")
    recommended_value: Optional[Any] = Field(None, description="Expected/approved value")
    variance: Optional[Any] = Field(None, description="Variance (usually percentage)")
    remark_code: Optional[str] = Field(None, description="Standardized remark code")
    remark_text: str = Field(..., description="Human-readable explanation")
    details: Optional[Dict[str, Any]] = Field(None, description="Additional structured data")


class ServiceLineSummary(BaseModel):
    """Summary of a single service line."""

    line_id: Any = Field(..., description="Line item identifier")
    service_code: Optional[str] = Field(None, description="Service/procedure code")
    drug_code: Optional[str] = Field(None, description="Drug code")
    quantity: float = Field(..., description="Quantity claimed")
    unit_price: float = Field(..., description="Unit price")


class ClaimSummary(BaseModel):
    """High-level claim summary."""

    claim_id: str
    # Any, matching ServiceLineSummary.line_id above: the real HIP schema's enrollee_id (claims.
    # client_name, a FK into users.id) is an integer, not a string — found via a real end-to-end
    # vetting request that crashed on response serialization because this field was declared
    # str-only.
    enrollee_id: Optional[Any] = None
    facility: str
    total_submitted_amount: float
    total_recommended_amount: float
    service_line_count: int
    service_lines: List[ServiceLineSummary]


class AIRecommendation(BaseModel):
    """AI-generated recommendation."""

    narrative: str = Field(..., description="2-4 sentence clinical/financial summary")
    overall_recommendation: str = Field(..., description="APPROVE | QUERY | REJECT")
    confidence: str = Field(..., description="HIGH | MEDIUM | LOW")
    key_concerns: List[str] = Field(..., description="List of main issues found")
    generated_by: str = Field(..., description="Model identifier or 'rule-based fallback'")


class VettingMetadata(BaseModel):
    """Metadata about the vetting process."""

    vetting_id: str = Field(..., description="Unique identifier for this vetting run")
    timestamp: str = Field(..., description="ISO8601 timestamp")
    duration_ms: int = Field(..., description="Processing time in milliseconds")
    checks_run: List[str] = Field(..., description="List of checks that were executed")


class VetClaimResponse(BaseModel):
    """Response body for POST /api/v1/vetting/claim."""

    claim_id: str
    org_id: str
    vetting_status: str = Field(..., description="Overall status: PASS | QUERY | REJECT")
    checks: List[CheckResultSchema]
    claim_summary: ClaimSummary
    ai_recommendation: Optional[AIRecommendation] = None
    metadata: VettingMetadata


class ClaimListItem(BaseModel):
    """One row of GET /api/v1/vetting/claims — deliberately lighter than ClaimSummary above
    (no service lines/facility): this is a discovery index, not a vetting result."""

    claim_id: str
    created_at: datetime
    status: Optional[str] = None
    total_amount: Optional[float] = None


class ListClaimsResponse(BaseModel):
    """Response body for GET /api/v1/vetting/claims."""

    claims: List[ClaimListItem]
    count: int
