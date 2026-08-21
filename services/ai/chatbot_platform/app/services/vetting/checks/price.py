"""
Price comparison check.

Validates claimed service/drug prices against approved tariffs.
"""

from decimal import Decimal
from typing import Dict, List, Optional

from .base import CheckResult, CheckStatus


def check_price_variance(
    service_lines: List[Dict],
    tariffs: Dict[str, Dict],
    tolerance_pct: float = 0.0,
    drug_stats: Optional[Dict[int, Dict]] = None,
    provider_risk: Optional[Dict[str, any]] = None,
) -> List[CheckResult]:
    """
    Compare submitted prices against approved tariffs with intelligent thresholds.

    Args:
        service_lines: List of claim line items with service_code/drug_code and unit_price
        tariffs: Map of service_code -> {approved_price, effective_date}
        tolerance_pct: Fallback tolerance percentage if no stats available
        drug_stats: Optional historical statistics for intelligent thresholds
        provider_risk: Optional provider risk profile for risk-based adjustment

    Returns:
        List of CheckResult, one per service line
    """
    from ..stats_loader import VettingStatsLoader
    stats_loader = VettingStatsLoader()

    results = []

    for line in service_lines:
        line_id = line.get("line_id") or line.get("item_id") or line.get("id")
        service_code = line.get("service_code") or line.get("drug_code")

        if not service_code:
            results.append(CheckResult(
                check_name="price_comparison",
                status=CheckStatus.QUERY,
                reason=f"Price check could not be completed because no service or drug code was provided.",
                remark_code="NO_SERVICE_CODE",
                remark_text=f"Line {line_id}: No service/drug code specified",
                details={"line_id": line_id},
            ))
            continue

        submitted_price = _parse_decimal(line.get("unit_price"))
        quantity = _parse_decimal(line.get("quantity", 1))

        if submitted_price is None:
            results.append(CheckResult(
                check_name="price_comparison",
                status=CheckStatus.QUERY,
                reason=f"Price check could not be completed because no unit price was specified for service {service_code}.",
                remark_code="NO_PRICE",
                remark_text=f"Line {line_id}: No price specified",
                details={"line_id": line_id, "service_code": service_code},
            ))
            continue

        tariff = tariffs.get(service_code)

        if not tariff:
            results.append(CheckResult(
                check_name="price_comparison",
                status=CheckStatus.QUERY,
                reason=f"No approved tariff found for service {service_code}, submitted at ₦{float(submitted_price):,.2f}. Manual review required.",
                remark_code="NO_TARIFF",
                remark_text=f"Line {line_id}: No tariff found for {service_code}",
                submitted_value=float(submitted_price),
                recommended_value=None,
                details={
                    "line_id": line_id,
                    "service_code": service_code,
                    "quantity": float(quantity),
                },
            ))
            continue

        approved_price = _parse_decimal(tariff.get("approved_price"))
        service_name = tariff.get("service_name", f"service {service_code}")

        if approved_price is None or approved_price <= 0:
            results.append(CheckResult(
                check_name="price_comparison",
                status=CheckStatus.QUERY,
                reason=f"Tariff data for {service_name} is invalid or missing. Submitted price ₦{float(submitted_price):,.2f} cannot be validated.",
                remark_code="INVALID_TARIFF",
                remark_text=f"Line {line_id}: Invalid tariff price for {service_code}",
                submitted_value=float(submitted_price),
                recommended_value=float(approved_price) if approved_price else None,
                details={"line_id": line_id, "service_code": service_code, "service_name": service_name},
            ))
            continue

        # Calculate variance
        variance_amount = submitted_price - approved_price
        variance_pct = (variance_amount / approved_price) * Decimal(100)

        line_total_submitted = submitted_price * quantity
        line_total_approved = approved_price * quantity

        # Get intelligent thresholds from stats (or fallback)
        drug_code = line.get("drug_code")
        stats = drug_stats.get(drug_code) if drug_stats and drug_code else None
        thresholds = stats_loader.get_price_threshold(stats, tolerance_pct, provider_risk)

        query_threshold = Decimal(str(thresholds["query_threshold"]))
        fail_threshold = Decimal(str(thresholds["fail_threshold"]))

        # Calculate price multiplier
        price_multiplier = submitted_price / approved_price

        if price_multiplier > query_threshold:
            # Price exceeds historical patterns
            if price_multiplier >= fail_threshold:
                status = CheckStatus.FAIL
                remark_code = "PRICE_EXCEEDS_TARIFF"
            else:
                status = CheckStatus.QUERY
                remark_code = "PRICE_ABOVE_TYPICAL"

            # Build reason with context. get_price_threshold() (stats_loader.py) returns
            # 'unit_price_stats' or 'line_total_stats' for a stats-driven threshold — never the
            # literal string 'stats' — so this check always fell through to the generic
            # "% tolerance" wording even when a real historical P90 (and provider-risk
            # adjustment) drove the flag. Found via a live vetting-engine test where a
            # unit-price-stats-driven FAIL displayed "using 0.0% tolerance" instead of the
            # actual P90 basis for the decision — a real explainability bug in a fraud-detection
            # product where reviewers rely on this text to understand why a claim was flagged.
            p90_value = thresholds.get("p90_unit_price", thresholds.get("p90_price"))
            method_desc = (
                f"based on historical data (P90: ₦{p90_value:,.2f})"
                if thresholds["method"] in ("unit_price_stats", "line_total_stats") and p90_value is not None
                else f"using {tolerance_pct}% tolerance"
            )

            remark_text = (
                f"Line {line_id}: Submitted price {float(submitted_price):.2f} "
                f"exceeds tariff {float(approved_price):.2f} by {float(variance_pct):.1f}%"
            )
            reason = (
                f"The submitted price of ₦{float(submitted_price):,.2f} for {service_name} "
                f"exceeds the approved tariff of ₦{float(approved_price):,.2f} by {float(variance_pct):.1f}% "
                f"({method_desc}), resulting in an overcharge of ₦{float(variance_amount):,.2f} per unit."
            )
        elif variance_pct < -10:  # Significantly under tariff
            status = CheckStatus.QUERY
            remark_code = "PRICE_BELOW_TARIFF"
            remark_text = (
                f"Line {line_id}: Submitted price {float(submitted_price):.2f} "
                f"is {float(-variance_pct):.1f}% below tariff {float(approved_price):.2f}"
            )
            reason = (
                f"The submitted price of ₦{float(submitted_price):,.2f} for {service_name} "
                f"is {float(-variance_pct):.1f}% below the approved tariff of ₦{float(approved_price):,.2f}. "
                f"This unusually low price requires verification."
            )
        else:
            status = CheckStatus.PASS
            remark_code = "PRICE_WITHIN_TOLERANCE"
            remark_text = f"Line {line_id}: Price within acceptable range"
            reason = (
                f"The submitted price of ₦{float(submitted_price):,.2f} for {service_name} "
                f"is within acceptable range of the approved tariff (₦{float(approved_price):,.2f})."
            )

        results.append(CheckResult(
            check_name="price_comparison",
            status=status,
            reason=reason,
            remark_code=remark_code,
            remark_text=remark_text,
            submitted_value=float(submitted_price),
            recommended_value=float(approved_price),
            variance=float(variance_pct),
            details={
                "line_id": line_id,
                "service_code": service_code,
                "service_name": service_name,
                "quantity": float(quantity),
                "line_total_submitted": float(line_total_submitted),
                "line_total_approved": float(line_total_approved),
                "effective_date": tariff.get("effective_date"),
            },
        ))

    return results


def _parse_decimal(value: any) -> Optional[Decimal]:
    """Parse a value to Decimal, handling None and invalid values."""
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (ValueError, TypeError):
        return None
