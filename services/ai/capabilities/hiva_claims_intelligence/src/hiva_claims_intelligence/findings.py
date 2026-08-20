"""
Typed findings over the vetting engine's check results, and the classifications the claims
capabilities are built from.

The upstream engine emits `CheckResult.to_dict()` rows (chatbot_platform
app/services/vetting/checks/base.py): check_name, status (PASS|QUERY|FAIL), reason, remark_code,
remark_text, submitted/recommended values, variance, details. This module gives that shape a
validated model and — crucially — encodes the *meaning* of the remark-code vocabulary in exactly
one place, verified against the check sources on 2026-07-31:

    price_comparison:    PRICE_EXCEEDS_TARIFF (FAIL) · PRICE_ABOVE_TYPICAL (QUERY) ·
                         PRICE_BELOW_TARIFF (QUERY) · PRICE_WITHIN_TOLERANCE (PASS) ·
                         NO_SERVICE_CODE · NO_PRICE · NO_TARIFF · INVALID_TARIFF (data gaps)
    dosage_validation:   INVALID_DAYS_SUPPLY · HIGH_QUANTITY_PER_DAY ·
                         INCOMPLETE_DOSAGE_DATA · DOSAGE_VALID
    drug_flag_check:     REQUIRES_PRIOR_AUTH · HIGH_COST_BIOLOGIC · CONTROLLED_SUBSTANCE ·
                         BRAND_WITH_GENERIC_AVAILABLE · DUPLICATE_DRUG_CLASS ·
                         DRUG_NOT_IN_CATALOG · NO_RESTRICTIONS
    eligibility_check:   NO_ENROLLEE_DATA · ENROLLEE_NOT_ACTIVE · NO_CLAIM_DATE ·
                         SERVICE_BEFORE_ENROLLMENT · SERVICE_AFTER_TERMINATION ·
                         DEPENDANT_NOT_ELIGIBLE · ELIGIBLE

An unknown remark code (a future upstream addition) is never an error: it classifies as neutral
and flows through untouched, so upstream evolving does not break this package — the same
"pass the rest through" posture HivaTraceCapability took with `raw`.
"""

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

PRICE_CHECK = "price_comparison"
DOSAGE_CHECK = "dosage_validation"
DRUG_FLAG_CHECK = "drug_flag_check"
ELIGIBILITY_CHECK = "eligibility_check"

OVERBILLING_CODES = frozenset({"PRICE_EXCEEDS_TARIFF", "PRICE_ABOVE_TYPICAL"})
UNDERBILLING_CODES = frozenset({"PRICE_BELOW_TARIFF"})
DATA_GAP_CODES = frozenset(
    {
        # price: the line could not be validated at all
        "NO_SERVICE_CODE",
        "NO_PRICE",
        "NO_TARIFF",
        "INVALID_TARIFF",
        # dosage / drug catalog
        "INCOMPLETE_DOSAGE_DATA",
        "DRUG_NOT_IN_CATALOG",
        "INVALID_DAYS_SUPPLY",
        # eligibility
        "NO_ENROLLEE_DATA",
        "NO_CLAIM_DATE",
    }
)
DEVIATION_CODES = frozenset(
    {
        # departures from tariff / historical pattern — the engine's thresholds are
        # stats-informed (P90 of an agency's own history) whenever history exists
        "PRICE_EXCEEDS_TARIFF",
        "PRICE_ABOVE_TYPICAL",
        "PRICE_BELOW_TARIFF",
        # utilization outliers
        "HIGH_QUANTITY_PER_DAY",
        "DUPLICATE_DRUG_CLASS",
    }
)
RESTRICTION_FLAG_CODES = frozenset(
    {
        "REQUIRES_PRIOR_AUTH",
        "HIGH_COST_BIOLOGIC",
        "CONTROLLED_SUBSTANCE",
        "BRAND_WITH_GENERIC_AVAILABLE",
        "DUPLICATE_DRUG_CLASS",
    }
)
PRIOR_AUTH_CODES = frozenset({"REQUIRES_PRIOR_AUTH"})
"""Phase 3 (docs/platform/PHASE3-REVENUE-INTELLIGENCE.md): the one RESTRICTION_FLAG_CODES member
specific to prior authorization, split out for claims.prior_authorization_flag — a narrower lens
than claims.drug_safety, which already reports the full restriction set."""


class FindingStatus(str, Enum):
    PASS = "PASS"
    QUERY = "QUERY"
    FAIL = "FAIL"


class Finding(BaseModel):
    """One check result, typed. Field names follow the upstream vocabulary so a reader can
    trace any finding straight back to the emitting check."""

    check: str
    status: FindingStatus
    remark_code: str | None = None
    reason: str
    line_id: Any | None = None
    service_code: Any | None = None
    service_name: str | None = None
    submitted_value: float | None = None
    recommended_value: float | None = None
    variance_pct: float | None = None
    details: dict[str, Any] = Field(default_factory=dict)

    @property
    def is_data_gap(self) -> bool:
        return self.remark_code in DATA_GAP_CODES


def parse_findings(checks: list[dict[str, Any]]) -> list[Finding]:
    """Upstream check dicts → typed findings. Tolerant of absent optional fields (older engine
    versions), strict about the three fields nothing can work without."""
    findings: list[Finding] = []
    for row in checks:
        details = row.get("details") or {}
        findings.append(
            Finding(
                check=row["check_name"],
                status=FindingStatus(row["status"]),
                remark_code=row.get("remark_code"),
                reason=row["reason"],
                line_id=details.get("line_id"),
                service_code=details.get("service_code"),
                service_name=details.get("service_name"),
                submitted_value=_as_float(row.get("submitted_value")),
                recommended_value=_as_float(row.get("recommended_value")),
                variance_pct=_as_float(row.get("variance")),
                details=details,
            )
        )
    return findings


def price_findings(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if f.check == PRICE_CHECK]


def line_delta(finding: Finding) -> float | None:
    """Submitted-minus-approved line total, when the price check computed both. Positive means
    the line was billed above tariff."""
    submitted = _as_float(finding.details.get("line_total_submitted"))
    approved = _as_float(finding.details.get("line_total_approved"))
    if submitted is None or approved is None:
        return None
    return submitted - approved


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
