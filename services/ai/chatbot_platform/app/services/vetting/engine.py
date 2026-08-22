"""
Vetting Engine - Main orchestrator for claims vetting.

Coordinates data loading, check execution, and AI recommendation generation.
"""

import logging
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional
from uuid import UUID

from app.core.config import settings

from .checks import (
    check_dosage_validity,
    check_drug_restrictions,
    check_enrollee_eligibility,
    check_price_variance,
)
from .data_loader import VettingDataLoader
from .llm import BedrockLLMClient

logger = logging.getLogger(__name__)


class VettingEngine:
    """
    Main engine for AI-assisted claims vetting.

    Orchestrates:
    1. Data loading from org database
    2. Execution of deterministic vetting checks
    3. LLM-powered recommendation generation
    4. Response assembly
    """

    def __init__(self):
        """Initialize engine with data loader and LLM client."""
        self.data_loader = VettingDataLoader()

        # Initialize LLM client (may be None if AWS credentials not configured)
        try:
            timeout = int(os.getenv("VETTING_BEDROCK_TIMEOUT_SECONDS", "15"))
            self.llm_client = BedrockLLMClient(timeout_seconds=timeout)
        except Exception as e:
            logger.warning(f"LLM client initialization failed: {e} — will use rule-based fallback")
            self.llm_client = None

    async def vet_claim(
        self,
        claim_id: str,
        org_id: UUID,
        connection: Any,
        options: Optional[Dict] = None,
        expected_agency_id: Optional[int] = None,
    ) -> Dict:
        """
        Execute complete vetting workflow for a claim.

        Args:
            claim_id: Claim identifier
            org_id: Organization ID (for logging and tracking)
            connection: Database connection (from DynamicConnectionManager)
            options: Vetting options (checks to run, thresholds, etc.)
            expected_agency_id: the requesting org's Organization.hip_agency_id, when set —
                passed straight through to data_loader.load_claim_data(), which is where the
                actual cross-tenant check lives (see that method's docstring for why).

        Returns:
            Complete vetting response dictionary
        """
        vetting_id = str(uuid.uuid4())
        start_time = time.monotonic()
        timestamp = datetime.now(timezone.utc)

        logger.info(f"[{vetting_id}] Starting vetting for claim {claim_id}, org {org_id}")

        # Parse options
        options = options or {}
        enabled_checks = set(options.get("checks", []) or self._default_checks())
        include_ai = options.get("include_ai_recommendation", True)
        price_tolerance = float(os.getenv("VETTING_PRICE_TOLERANCE_PCT", "0"))

        try:
            # Step 1: Load all data
            logger.info(f"[{vetting_id}] Loading claim data")
            data = await self.data_loader.load_claim_data(
                claim_id, connection, expected_agency_id=expected_agency_id
            )

            claim = data["claim"]
            service_lines = data["service_lines"]
            enrollee = data["enrollee"]
            plan = data["plan"]
            tariffs = data["tariffs"]
            drugs = data["drugs"]
            drug_stats = data.get("drug_stats", {})  # Historical statistics
            provider_risk = data.get("provider_risk")  # Provider risk profile

            # Step 2: Run intelligent data-driven checks
            logger.info(f"[{vetting_id}] Running vetting checks: {enabled_checks}")
            if drug_stats:
                logger.info(f"[{vetting_id}] Using historical stats for {len(drug_stats)} drugs")
            if provider_risk:
                logger.info(
                    f"[{vetting_id}] Provider risk: {provider_risk.get('risk_level', 'UNKNOWN')} "
                    f"(score {provider_risk.get('risk_score', 0):.1f})"
                )

            all_check_results = []

            if "price" in enabled_checks:
                price_results = check_price_variance(
                    service_lines, tariffs, price_tolerance, drug_stats, provider_risk
                )
                all_check_results.extend(price_results)

            if "dosage" in enabled_checks:
                dosage_results = check_dosage_validity(service_lines, drugs, drug_stats)
                all_check_results.extend(dosage_results)

            if "eligibility" in enabled_checks:
                eligibility_results = check_enrollee_eligibility(claim, enrollee, plan, service_lines)
                all_check_results.extend(eligibility_results)

            if "drug_flags" in enabled_checks:
                drug_flag_results = check_drug_restrictions(service_lines, drugs)
                all_check_results.extend(drug_flag_results)

            # Step 3: Calculate totals and status
            claim_summary = self._build_claim_summary(claim, service_lines, all_check_results)
            overall_status = self._determine_overall_status(all_check_results, provider_risk)

            # Step 4: Generate AI recommendation
            ai_recommendation = None
            if include_ai and self.llm_client:
                logger.info(f"[{vetting_id}] Generating AI recommendation")
                check_dicts = [result.to_dict() for result in all_check_results]
                ai_recommendation = await self.llm_client.generate_recommendation(
                    claim_summary,
                    check_dicts,
                )
            elif include_ai:
                logger.warning(f"[{vetting_id}] AI recommendation requested but LLM client unavailable")
                # Generate rule-based fallback
                from .llm import BedrockLLMClient
                fallback_client = BedrockLLMClient()
                check_dicts = [result.to_dict() for result in all_check_results]
                ai_recommendation = fallback_client._fallback_response(
                    check_dicts,
                    reason="llm_client_not_configured",
                )

            # Step 5: Assemble response
            duration_ms = int((time.monotonic() - start_time) * 1000)

            response = {
                "claim_id": claim_id,
                "org_id": str(org_id),
                "vetting_status": overall_status,
                "checks": [result.to_dict() for result in all_check_results],
                "claim_summary": claim_summary,
                "ai_recommendation": ai_recommendation,
                "metadata": {
                    "vetting_id": vetting_id,
                    "timestamp": timestamp.isoformat(),
                    "duration_ms": duration_ms,
                    "checks_run": list(enabled_checks),
                },
            }

            logger.info(
                f"[{vetting_id}] Vetting complete: {overall_status}, "
                f"{len(all_check_results)} checks, {duration_ms}ms"
            )

            return response

        except Exception as e:
            duration_ms = int((time.monotonic() - start_time) * 1000)
            logger.error(f"[{vetting_id}] Vetting failed after {duration_ms}ms: {e}", exc_info=True)
            raise

    def _default_checks(self) -> List[str]:
        """Get default checks from config or use standard set."""
        default = os.getenv("VETTING_DEFAULT_CHECKS", "price,dosage,eligibility,drug_flags")
        return [c.strip() for c in default.split(",")]

    def _build_claim_summary(
        self,
        claim: Dict,
        service_lines: List[Dict],
        check_results: List,
    ) -> Dict:
        """
        Build high-level claim summary for response.

        Includes totals, enrollee info, and service line summaries.
        """
        # Calculate total submitted
        total_submitted = Decimal(0)
        for line in service_lines:
            unit_price = self._parse_decimal(line.get("unit_price", 0))
            quantity = self._parse_decimal(line.get("quantity", 1))
            total_submitted += unit_price * quantity

        # Calculate total recommended (from price check results)
        total_recommended = Decimal(0)
        for result in check_results:
            if result.check_name == "price_comparison" and result.details:
                approved = result.details.get("line_total_approved")
                if approved:
                    total_recommended += Decimal(str(approved))

        # If no price checks run, recommended = submitted
        if total_recommended == 0:
            total_recommended = total_submitted

        return {
            "claim_id": claim.get("claim_id"),
            "enrollee_id": claim.get("enrollee_id"),
            "facility": claim.get("facility_name") or claim.get("facility_code") or "Unknown",
            "total_submitted_amount": float(total_submitted),
            "total_recommended_amount": float(total_recommended),
            "service_line_count": len(service_lines),
            "service_lines": [
                {
                    "line_id": line.get("line_id") or line.get("id"),
                    "service_code": str(line.get("service_code")) if line.get("service_code") else None,
                    "drug_code": str(line.get("drug_code")) if line.get("drug_code") else None,
                    "quantity": float(self._parse_decimal(line.get("quantity", 1))),
                    "unit_price": float(self._parse_decimal(line.get("unit_price", 0))),
                }
                for line in service_lines
            ],
        }

    def _determine_overall_status(
        self, check_results: List, provider_risk: Optional[Dict] = None
    ) -> str:
        """
        Determine overall vetting status from check results.

        Args:
            check_results: List of check results
            provider_risk: Optional provider risk profile

        Returns: PASS | QUERY | REJECT
        """
        fail_count = sum(1 for r in check_results if r.status.value == "FAIL")
        query_count = sum(1 for r in check_results if r.status.value == "QUERY")
        pass_count = sum(1 for r in check_results if r.status.value == "PASS")

        # PRIORITY 4: Risk-based routing for CRITICAL providers
        if provider_risk and provider_risk.get('risk_level') == 'CRITICAL':
            # CRITICAL providers always get manual review
            if fail_count > 0:
                return "REJECT"
            else:
                return "QUERY"  # Force QUERY even if all checks pass

        # Standard logic
        if fail_count > 0:
            return "REJECT"
        elif query_count > 0:
            return "QUERY"
        else:
            # PRIORITY 3: Allow PASS status for clean claims
            return "PASS"

    def _parse_decimal(self, value: Any) -> Decimal:
        """Parse value to Decimal, defaulting to 0."""
        if value is None:
            return Decimal(0)
        try:
            return Decimal(str(value))
        except (ValueError, TypeError):
            return Decimal(0)


# Import os for environment variables
import os
