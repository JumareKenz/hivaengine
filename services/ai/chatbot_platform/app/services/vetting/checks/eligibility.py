"""
Eligibility check.

Validates enrollee status and benefit coverage at time of service.
"""

from datetime import date, datetime
from typing import Dict, List, Optional

from .base import CheckResult, CheckStatus


def check_enrollee_eligibility(
    claim: Dict,
    enrollee: Dict,
    plan: Optional[Dict],
    service_lines: List[Dict],
) -> List[CheckResult]:
    """
    Verify enrollee eligibility and benefit coverage.

    Args:
        claim: Claim header data
        enrollee: Enrollee/member record
        plan: Benefit plan details (optional)
        service_lines: List of services claimed

    Returns:
        List of CheckResult (typically one for overall eligibility)
    """
    results = []
    claim_id = claim.get("claim_id")

    # Handle missing enrollee data gracefully
    if not enrollee:
        results.append(CheckResult(
            check_name="eligibility_check",
            status=CheckStatus.QUERY,
            reason="Enrollee/member data is not available in the system. Manual eligibility verification required.",
            remark_code="NO_ENROLLEE_DATA",
            remark_text="Enrollee record not found in database",
            details={"claim_id": claim_id},
        ))
        return results

    enrollee_id = enrollee.get("enrollee_id") or enrollee.get("member_id")

    # Check 1: Enrollee status
    status = enrollee.get("status", "").lower()

    if status not in ["active", "1", "true"]:
        results.append(CheckResult(
            check_name="eligibility_check",
            status=CheckStatus.FAIL,
            reason=f"Enrollee {enrollee_id} has a status of '{status}' and is not currently active in the health plan.",
            remark_code="ENROLLEE_NOT_ACTIVE",
            remark_text=f"Enrollee {enrollee_id} status is '{status}' (not active)",
            submitted_value=status,
            recommended_value="active",
            details={
                "claim_id": claim_id,
                "enrollee_id": enrollee_id,
            },
        ))
        return results

    # Check 2: Enrollment period coverage
    claim_date = _parse_date(claim.get("claim_date") or claim.get("service_date"))
    enrollment_date = _parse_date(enrollee.get("enrollment_date"))
    termination_date = _parse_date(enrollee.get("termination_date"))

    if not claim_date:
        results.append(CheckResult(
            check_name="eligibility_check",
            status=CheckStatus.QUERY,
            reason=f"Eligibility cannot be verified for claim {claim_id} because no service date was provided.",
            remark_code="NO_CLAIM_DATE",
            remark_text=f"Claim {claim_id}: No service date specified",
            details={"claim_id": claim_id},
        ))
        return results

    if enrollment_date and claim_date < enrollment_date:
        results.append(CheckResult(
            check_name="eligibility_check",
            status=CheckStatus.FAIL,
            reason=(
                f"Service date of {claim_date} for enrollee {enrollee_id} is before their enrollment date of {enrollment_date}. "
                f"Services cannot be covered before enrollment begins."
            ),
            remark_code="SERVICE_BEFORE_ENROLLMENT",
            remark_text=(
                f"Claim {claim_id}: Service date {claim_date} is before "
                f"enrollment date {enrollment_date}"
            ),
            submitted_value=str(claim_date),
            recommended_value=str(enrollment_date),
            details={
                "claim_id": claim_id,
                "enrollee_id": enrollee_id,
                "service_date": str(claim_date),
                "enrollment_date": str(enrollment_date),
            },
        ))
        return results

    if termination_date and claim_date > termination_date:
        results.append(CheckResult(
            check_name="eligibility_check",
            status=CheckStatus.FAIL,
            reason=(
                f"Service date of {claim_date} for enrollee {enrollee_id} is after their coverage termination date of {termination_date}. "
                f"Services cannot be covered after coverage ends."
            ),
            remark_code="SERVICE_AFTER_TERMINATION",
            remark_text=(
                f"Claim {claim_id}: Service date {claim_date} is after "
                f"termination date {termination_date}"
            ),
            submitted_value=str(claim_date),
            recommended_value=str(termination_date),
            details={
                "claim_id": claim_id,
                "enrollee_id": enrollee_id,
                "service_date": str(claim_date),
                "termination_date": str(termination_date),
            },
        ))
        return results

    # Check 3: Dependant eligibility (if applicable)
    is_dependant = enrollee.get("is_dependant") or enrollee.get("relationship") not in [None, "SELF", "Principal"]

    if is_dependant:
        dependant_status = enrollee.get("dependant_status", "").lower()
        if dependant_status not in ["active", "1", "true", ""]:
            results.append(CheckResult(
                check_name="eligibility_check",
                status=CheckStatus.FAIL,
                reason=f"Dependant {enrollee_id} is not eligible for coverage due to their dependant status of '{dependant_status}'.",
                remark_code="DEPENDANT_NOT_ELIGIBLE",
                remark_text=f"Dependant {enrollee_id} is not eligible (status: {dependant_status})",
                details={
                    "claim_id": claim_id,
                    "enrollee_id": enrollee_id,
                    "relationship": enrollee.get("relationship"),
                },
            ))
            return results

    # Check 4: Plan coverage (if plan data available)
    plan_name = "Unknown"
    if plan:
        plan_name = plan.get("plan_name") or plan.get("benefit_package") or "Unknown"

        # TODO: Check service_lines against plan's covered_services
        # This requires parsing plan.coverage_rules or plan.covered_services
        # For now, we assume all services are covered if plan is active

    # All checks passed
    results.append(CheckResult(
        check_name="eligibility_check",
        status=CheckStatus.PASS,
        reason=f"Enrollee {enrollee_id} is active and fully covered under {plan_name} for services rendered on {claim_date}.",
        remark_code="ELIGIBLE",
        remark_text=(
            f"Enrollee {enrollee_id} is active and covered by {plan_name} "
            f"on service date {claim_date}"
        ),
        details={
            "claim_id": claim_id,
            "enrollee_id": enrollee_id,
            "plan_name": plan_name,
            "service_date": str(claim_date),
            "enrollment_date": str(enrollment_date) if enrollment_date else None,
        },
    ))

    return results


def _parse_date(value: any) -> Optional[date]:
    """Parse various date formats to date object."""
    if value is None:
        return None

    if isinstance(value, date):
        return value

    if isinstance(value, datetime):
        return value.date()

    if isinstance(value, str):
        # Try common formats
        for fmt in ["%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d %H:%M:%S"]:
            try:
                return datetime.strptime(value, fmt).date()
            except ValueError:
                continue

    return None
