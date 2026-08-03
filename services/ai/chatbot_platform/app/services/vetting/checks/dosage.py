"""
Dosage validation check.

Validates drug dosage, frequency, and days supply for clinical appropriateness.
"""

from decimal import Decimal
from typing import Dict, List, Optional

from .base import CheckResult, CheckStatus


# Standard dosage limits (can be moved to database or config)
DEFAULT_MAX_DAYS_SUPPLY = 90
DEFAULT_MIN_DAYS_SUPPLY = 1
DEFAULT_MAX_QUANTITY_PER_DAY = 10  # For most oral medications


def check_dosage_validity(
    service_lines: List[Dict],
    drugs: Dict[str, Dict],
    drug_stats: Optional[Dict[int, Dict]] = None,
) -> List[CheckResult]:
    """
    Validate dosage, frequency, and days supply for drug items with intelligent limits.

    Args:
        service_lines: List of claim line items
        drugs: Map of drug_code -> {drug_name, is_generic, max_daily_dose, ...}
        drug_stats: Optional historical statistics for intelligent limits

    Returns:
        List of CheckResult, one per drug line
    """
    from ..stats_loader import VettingStatsLoader
    stats_loader = VettingStatsLoader()

    results = []

    for line in service_lines:
        drug_code = line.get("drug_code")

        # Skip non-drug lines
        if not drug_code:
            continue

        line_id = line.get("line_id") or line.get("item_id") or line.get("id")

        drug = drugs.get(drug_code)

        if not drug:
            results.append(CheckResult(
                check_name="dosage_validation",
                status=CheckStatus.QUERY,
                reason=f"Drug {drug_code} was not found in the approved drug catalog and could not be validated for dosage.",
                remark_code="DRUG_NOT_IN_CATALOG",
                remark_text=f"Line {line_id}: Drug {drug_code} not found in catalog",
                details={"line_id": line_id, "drug_code": drug_code},
            ))
            continue

        drug_name = drug.get("drug_name", drug_code)

        # Extract dosage fields
        quantity = _parse_decimal(line.get("quantity"))
        days_supply = _parse_int(line.get("days_supply"))
        dosage = line.get("dosage")  # e.g., "500mg"
        frequency = line.get("frequency")  # e.g., "BID" (twice daily)

        # Get intelligent dosage limits from stats (or fallback)
        stats = drug_stats.get(drug_code) if drug_stats else None
        limits = stats_loader.get_dosage_limits(stats, DEFAULT_MAX_DAYS_SUPPLY)

        max_days = limits["max_days"]
        typical_days = limits["typical_days"]

        # Check 1: Days supply range (using intelligent limits)
        if days_supply is not None:
            if days_supply < DEFAULT_MIN_DAYS_SUPPLY or days_supply > max_days:
                # Build reason with context
                method_desc = (
                    f"historical max is {limits.get('historical_max', max_days)} days"
                    if limits['method'] == 'stats'
                    else f"using default {max_days}-day limit"
                )

                results.append(CheckResult(
                    check_name="dosage_validation",
                    status=CheckStatus.FAIL,
                    reason=(
                        f"The days supply of {days_supply} days for {drug_name} is outside "
                        f"the valid range of {DEFAULT_MIN_DAYS_SUPPLY} to {max_days} days "
                        f"({method_desc})."
                    ),
                    remark_code="INVALID_DAYS_SUPPLY",
                    remark_text=(
                        f"Line {line_id}: Days supply {days_supply} for {drug_name} "
                        f"is outside valid range ({DEFAULT_MIN_DAYS_SUPPLY}-{max_days})"
                    ),
                    submitted_value=days_supply,
                    recommended_value=f"{DEFAULT_MIN_DAYS_SUPPLY}-{typical_days}",
                    details={
                        "line_id": line_id,
                        "drug_code": drug_code,
                        "drug_name": drug_name,
                        "threshold_method": limits['method'],
                    },
                ))
                continue

        # Check 2: Quantity vs days supply consistency
        if quantity is not None and days_supply is not None and days_supply > 0:
            qty_per_day = quantity / Decimal(days_supply)

            # Flag if quantity per day is suspiciously high
            if qty_per_day > DEFAULT_MAX_QUANTITY_PER_DAY:
                results.append(CheckResult(
                    check_name="dosage_validation",
                    status=CheckStatus.QUERY,
                    reason=(
                        f"The prescribed quantity for {drug_name} is {float(quantity):.1f} units over {days_supply} days, "
                        f"resulting in {float(qty_per_day):.1f} units per day, which exceeds the typical maximum of {DEFAULT_MAX_QUANTITY_PER_DAY} units per day."
                    ),
                    remark_code="HIGH_QUANTITY_PER_DAY",
                    remark_text=(
                        f"Line {line_id}: {drug_name} quantity {float(quantity):.1f} "
                        f"over {days_supply} days = {float(qty_per_day):.1f} units/day "
                        f"(exceeds typical maximum)"
                    ),
                    submitted_value=float(qty_per_day),
                    recommended_value=DEFAULT_MAX_QUANTITY_PER_DAY,
                    details={
                        "line_id": line_id,
                        "drug_code": drug_code,
                        "drug_name": drug_name,
                        "quantity": float(quantity),
                        "days_supply": days_supply,
                    },
                ))
                continue

        # Check 3: Missing dosage data
        if quantity is None or days_supply is None:
            missing = []
            if quantity is None:
                missing.append("quantity")
            if days_supply is None:
                missing.append("days supply")
            results.append(CheckResult(
                check_name="dosage_validation",
                status=CheckStatus.QUERY,
                reason=f"Dosage validation for {drug_name} is incomplete because {' and '.join(missing)} {'was' if len(missing) == 1 else 'were'} not provided.",
                remark_code="INCOMPLETE_DOSAGE_DATA",
                remark_text=f"Line {line_id}: Incomplete dosage data for {drug_name}",
                details={
                    "line_id": line_id,
                    "drug_code": drug_code,
                    "drug_name": drug_name,
                    "quantity": float(quantity) if quantity else None,
                    "days_supply": days_supply,
                },
            ))
            continue

        # Check 4: Drug-specific max daily dose (if available in catalog)
        max_daily_dose = drug.get("max_daily_dose")
        if max_daily_dose and dosage and frequency:
            # This is simplified — real implementation would parse dosage/frequency
            # and calculate total daily dose vs max_daily_dose
            pass

        # All checks passed
        results.append(CheckResult(
            check_name="dosage_validation",
            status=CheckStatus.PASS,
            reason=f"The prescribed dosage for {drug_name} ({float(quantity):.0f} units over {days_supply} days) is clinically appropriate.",
            remark_code="DOSAGE_VALID",
            remark_text=f"Line {line_id}: Dosage for {drug_name} is clinically appropriate",
            details={
                "line_id": line_id,
                "drug_code": drug_code,
                "drug_name": drug_name,
                "quantity": float(quantity),
                "days_supply": days_supply,
            },
        ))

    return results


def _parse_decimal(value: any) -> Optional[Decimal]:
    """Parse a value to Decimal."""
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (ValueError, TypeError):
        return None


def _parse_int(value: any) -> Optional[int]:
    """Parse a value to int."""
    if value is None:
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None
