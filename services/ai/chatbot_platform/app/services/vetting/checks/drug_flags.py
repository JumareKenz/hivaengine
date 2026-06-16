"""
Drug restriction and flag check.

Identifies restricted drugs requiring prior authorization or additional documentation.
"""

from typing import Dict, List, Set

from .base import CheckResult, CheckStatus


# Seed list of high-risk drug classes (can be moved to database)
HIGH_COST_BIOLOGICS = {
    "infliximab", "adalimumab", "rituximab", "bevacizumab", "trastuzumab",
}

CONTROLLED_SUBSTANCES = {
    "morphine", "oxycodone", "fentanyl", "hydrocodone", "tramadol",
    "diazepam", "alprazolam", "lorazepam", "midazolam",
}


def check_drug_restrictions(
    service_lines: List[Dict],
    drugs: Dict[str, Dict],
) -> List[CheckResult]:
    """
    Check for restricted drugs requiring authorization or documentation.

    Args:
        service_lines: List of claim line items
        drugs: Map of drug_code -> {drug_name, requires_prior_auth, restrictions, ...}

    Returns:
        List of CheckResult, one per restricted drug found
    """
    results = []
    seen_drug_classes: Set[str] = set()

    for line in service_lines:
        drug_code = line.get("drug_code")

        if not drug_code:
            continue

        line_id = line.get("line_id") or line.get("item_id") or line.get("id")

        drug = drugs.get(drug_code)

        if not drug:
            # Drug not in catalog — already flagged in dosage check
            continue

        drug_name = drug.get("drug_name", drug_code)
        drug_name_lower = drug_name.lower()

        # Check 1: Requires prior authorization (from database)
        requires_auth = drug.get("requires_prior_auth") or drug.get("requires_authorization")

        if requires_auth:
            restriction_reason = drug.get("restrictions") or drug.get("restriction_reason") or "Requires prior authorization"

            results.append(CheckResult(
                check_name="drug_flag_check",
                status=CheckStatus.FAIL,
                reason=f"{drug_name} requires prior authorization before it can be approved. Reason: {restriction_reason}",
                remark_code="REQUIRES_PRIOR_AUTH",
                remark_text=(
                    f"Line {line_id}: {drug_name} requires prior authorization — "
                    f"{restriction_reason}"
                ),
                details={
                    "line_id": line_id,
                    "drug_code": drug_code,
                    "drug_name": drug_name,
                    "reason": restriction_reason,
                },
            ))
            continue

        # Check 2: High-cost biologic
        is_biologic = any(biologic in drug_name_lower for biologic in HIGH_COST_BIOLOGICS)

        if is_biologic:
            results.append(CheckResult(
                check_name="drug_flag_check",
                status=CheckStatus.QUERY,
                reason=f"{drug_name} is a high-cost biologic medication that requires verification of medical necessity and confirmation of prior authorization.",
                remark_code="HIGH_COST_BIOLOGIC",
                remark_text=(
                    f"Line {line_id}: {drug_name} is a high-cost biologic — "
                    f"verify medical necessity and prior authorization"
                ),
                details={
                    "line_id": line_id,
                    "drug_code": drug_code,
                    "drug_name": drug_name,
                },
            ))
            continue

        # Check 3: Controlled substance
        is_controlled = any(substance in drug_name_lower for substance in CONTROLLED_SUBSTANCES)

        if is_controlled:
            results.append(CheckResult(
                check_name="drug_flag_check",
                status=CheckStatus.QUERY,
                reason=f"{drug_name} is a controlled substance that requires verification of prescriber credentials and prescription authenticity.",
                remark_code="CONTROLLED_SUBSTANCE",
                remark_text=(
                    f"Line {line_id}: {drug_name} is a controlled substance — "
                    f"verify prescriber credentials and prescription authenticity"
                ),
                details={
                    "line_id": line_id,
                    "drug_code": drug_code,
                    "drug_name": drug_name,
                },
            ))
            continue

        # Check 4: Brand vs generic
        is_generic = drug.get("is_generic")

        if is_generic is False:  # Explicitly branded
            # Check if a generic alternative exists
            generic_available = drug.get("generic_available")

            if generic_available:
                generic_alt = drug.get("generic_alternative") or "a generic equivalent"
                results.append(CheckResult(
                    check_name="drug_flag_check",
                    status=CheckStatus.QUERY,
                    reason=f"{drug_name} is a branded medication but {generic_alt} is available. Consider generic substitution for cost savings.",
                    remark_code="BRAND_WITH_GENERIC_AVAILABLE",
                    remark_text=(
                        f"Line {line_id}: {drug_name} is a branded drug with generic alternative — "
                        f"consider generic substitution for cost savings"
                    ),
                    details={
                        "line_id": line_id,
                        "drug_code": drug_code,
                        "drug_name": drug_name,
                        "generic_alternative": drug.get("generic_alternative"),
                    },
                ))
                continue

        # Check 5: Duplicate drug classes on same claim
        drug_class = drug.get("drug_class") or drug.get("therapeutic_class")

        if drug_class:
            if drug_class in seen_drug_classes:
                results.append(CheckResult(
                    check_name="drug_flag_check",
                    status=CheckStatus.QUERY,
                    reason=f"Multiple drugs from the same therapeutic class '{drug_class}' appear on this claim (including {drug_name}). Clinical rationale should be verified.",
                    remark_code="DUPLICATE_DRUG_CLASS",
                    remark_text=(
                        f"Line {line_id}: Multiple drugs from class '{drug_class}' on same claim — "
                        f"verify clinical rationale"
                    ),
                    details={
                        "line_id": line_id,
                        "drug_code": drug_code,
                        "drug_name": drug_name,
                        "drug_class": drug_class,
                    },
                ))
                continue

            seen_drug_classes.add(drug_class)

    # If no flags, add a PASS result
    if not results:
        results.append(CheckResult(
            check_name="drug_flag_check",
            status=CheckStatus.PASS,
            reason="No restricted or high-risk drugs were identified in this claim. All medications are approved for standard processing.",
            remark_code="NO_RESTRICTIONS",
            remark_text="No restricted drugs identified",
        ))

    return results
