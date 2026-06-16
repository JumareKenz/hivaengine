"""
Base classes and data structures for vetting checks.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Optional


class CheckStatus(str, Enum):
    """Status of an individual vetting check."""

    PASS = "PASS"
    QUERY = "QUERY"
    FAIL = "FAIL"


@dataclass
class CheckResult:
    """
    Result from a single vetting check.

    Attributes:
        check_name: Identifier for the check (e.g., "price_comparison")
        status: PASS, QUERY, or FAIL
        reason: Human-readable explanation with interpolated values (MANDATORY)
        submitted_value: The value submitted in the claim (if applicable)
        recommended_value: The recommended/expected value (if applicable)
        variance: Numeric variance between submitted and recommended (if applicable)
        remark_code: Standardized code for the issue found (e.g., "PRICE_EXCEEDS_TARIFF")
        remark_text: Human-readable explanation of the finding
        details: Additional structured data about the check result
    """

    check_name: str
    status: CheckStatus
    reason: str
    remark_text: str
    remark_code: Optional[str] = None
    submitted_value: Optional[Any] = None
    recommended_value: Optional[Any] = None
    variance: Optional[Any] = None
    details: Optional[Dict[str, Any]] = None

    def __post_init__(self):
        """Validate that reason is not empty."""
        if not self.reason or not self.reason.strip():
            raise ValueError(f"CheckResult.reason cannot be empty for check '{self.check_name}'")

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "check_name": self.check_name,
            "status": self.status.value,
            "reason": self.reason,
            "submitted_value": self.submitted_value,
            "recommended_value": self.recommended_value,
            "variance": self.variance,
            "remark_code": self.remark_code,
            "remark_text": self.remark_text,
            "details": self.details,
        }
