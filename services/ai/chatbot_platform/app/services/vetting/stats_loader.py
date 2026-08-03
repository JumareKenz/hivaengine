"""
Statistics loader for data-driven vetting.

Loads historical vetting statistics to replace hardcoded thresholds.
"""

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class VettingStatsLoader:
    """
    Loads historical vetting statistics for intelligent threshold detection.

    Uses the drug_vetting_stats table which contains agency-specific
    price and dosage patterns derived from historical claims.
    """

    async def load_drug_stats(
        self,
        connection: Any,
        agency_id: int,
        drug_ids: List[int],
    ) -> Dict[int, Dict[str, Any]]:
        """
        Load historical statistics for drugs.

        Args:
            connection: Database connection
            agency_id: Agency ID for filtering
            drug_ids: List of drug IDs to load stats for

        Returns:
            Dict mapping drug_id -> stats dict
        """
        if not drug_ids or not agency_id:
            return {}

        try:
            # Build query
            placeholders = ", ".join(["%s"] * len(drug_ids))
            sql = f"""
                SELECT
                    drug_id,
                    drug_name,
                    tariff_price,
                    avg_claimed_price,
                    avg_vetted_price,
                    p25_vetted_price,
                    p50_vetted_price,
                    p75_vetted_price,
                    p90_vetted_price,
                    avg_vetted_dose,
                    p50_vetted_dose,
                    p90_vetted_dose,
                    avg_vetted_frequency,
                    p50_vetted_frequency,
                    p90_vetted_frequency,
                    avg_vetted_days,
                    p50_vetted_days,
                    p75_vetted_days,
                    p90_vetted_days,
                    max_vetted_days,
                    total_claims,
                    adjustment_rate,
                    avg_price_reduction_pct,
                    avg_claimed_unit_price,
                    avg_vetted_unit_price,
                    p25_vetted_unit_price,
                    p50_vetted_unit_price,
                    p75_vetted_unit_price,
                    p90_vetted_unit_price,
                    min_vetted_unit_price,
                    max_vetted_unit_price
                FROM drug_vetting_stats
                WHERE agency_id = %s
                  AND drug_id IN ({placeholders})
            """

            params = [agency_id] + drug_ids

            # Execute query
            if hasattr(connection, "cursor"):
                # aiomysql
                async with connection.cursor() as cursor:
                    await cursor.execute(sql, params)
                    rows = await cursor.fetchall()

                    if not rows:
                        logger.debug(
                            f"No vetting stats found for agency {agency_id}, {len(drug_ids)} drugs"
                        )
                        return {}

                    columns = [desc[0] for desc in cursor.description]
                    stats = {}

                    for row in rows:
                        record = dict(zip(columns, row))
                        drug_id = record["drug_id"]
                        stats[drug_id] = record

                    logger.info(
                        f"Loaded vetting stats for {len(stats)}/{len(drug_ids)} drugs "
                        f"(agency {agency_id})"
                    )

                    return stats

            else:
                logger.warning(f"Unknown connection type for stats loading: {type(connection)}")
                return {}

        except Exception as e:
            logger.error(f"Failed to load vetting stats: {e}", exc_info=True)
            # Don't fail vetting if stats unavailable - return empty dict
            return {}

    def get_price_threshold(
        self,
        stats: Optional[Dict[str, Any]],
        fallback_tolerance_pct: float = 15.0,
        provider_risk: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, float]:
        """
        Get intelligent price thresholds from stats or fallback.

        Uses unit price statistics (Phase 5) when available for better accuracy.

        Args:
            stats: Drug statistics dict (or None)
            fallback_tolerance_pct: Fallback tolerance if no stats
            provider_risk: Provider risk profile for risk-based adjustment

        Returns:
            Dict with 'query_threshold' and 'fail_threshold' multipliers
        """
        if not stats:
            # Fallback to conservative thresholds
            return {
                "query_threshold": 1 + (fallback_tolerance_pct / 100),  # e.g., 1.15 for 15%
                "fail_threshold": 2.0,  # 100% markup
                "method": "fallback",
            }

        tariff = stats.get("tariff_price")

        if not tariff or tariff == 0:
            # No tariff data, use fallback
            return {
                "query_threshold": 1.15,
                "fail_threshold": 2.0,
                "method": "fallback_no_tariff",
            }

        # PHASE 5: Use unit price statistics when available (more accurate)
        p75_unit = stats.get("p75_vetted_unit_price")
        p90_unit = stats.get("p90_vetted_unit_price")

        if p75_unit and p90_unit:
            # Use unit price percentiles (normalized, quantity-independent)
            query_threshold = float(p75_unit) / float(tariff) * 1.25
            fail_threshold = float(p90_unit) / float(tariff) * 1.5

            # Sanity bounds
            query_threshold = max(1.1, min(query_threshold, 3.0))
            fail_threshold = max(1.5, min(fail_threshold, 5.0))

            # PRIORITY 1: Risk-based threshold adjustment (tuned after unit price fix)
            risk_modifier = "none"
            if provider_risk:
                risk_level = provider_risk.get('risk_level', 'UNKNOWN')
                if risk_level == 'LOW':
                    # More lenient for trusted providers (increased after unit price fix)
                    query_threshold *= 1.5
                    fail_threshold *= 2.0
                    risk_modifier = "lenient_for_low_risk"
                elif risk_level in ['HIGH', 'CRITICAL']:
                    # More strict for risky providers
                    query_threshold *= 0.8
                    fail_threshold *= 0.8
                    risk_modifier = "strict_for_high_risk"

            return {
                "query_threshold": query_threshold,
                "fail_threshold": fail_threshold,
                "method": "unit_price_stats",  # Phase 5 method
                "p75_unit_price": float(p75_unit),
                "p90_unit_price": float(p90_unit),
                "risk_modifier": risk_modifier,
            }

        # Fallback to line total statistics (Phase 4)
        p75 = stats.get("p75_vetted_price")
        p90 = stats.get("p90_vetted_price")

        if p75 and p90:
            query_threshold = float(p75) / float(tariff) * 1.25
            fail_threshold = float(p90) / float(tariff) * 1.5
        else:
            # Stats incomplete, use conservative fallback
            query_threshold = 1.15
            fail_threshold = 2.0

        # Sanity bounds
        query_threshold = max(1.1, min(query_threshold, 3.0))
        fail_threshold = max(1.5, min(fail_threshold, 5.0))

        # PRIORITY 1: Risk-based threshold adjustment (tuned after unit price fix)
        risk_modifier = "none"
        if provider_risk:
            risk_level = provider_risk.get('risk_level', 'UNKNOWN')
            if risk_level == 'LOW':
                # More lenient for trusted providers (increased after unit price fix)
                query_threshold *= 1.5
                fail_threshold *= 2.0
                risk_modifier = "lenient_for_low_risk"
            elif risk_level in ['HIGH', 'CRITICAL']:
                # More strict for risky providers
                query_threshold *= 0.8
                fail_threshold *= 0.8
                risk_modifier = "strict_for_high_risk"

        return {
            "query_threshold": query_threshold,
            "fail_threshold": fail_threshold,
            "method": "line_total_stats",  # Phase 4 method (less accurate)
            "p75_price": float(p75) if p75 else None,
            "p90_price": float(p90) if p90 else None,
            "risk_modifier": risk_modifier,
        }

    def get_dosage_limits(
        self,
        stats: Optional[Dict[str, Any]],
        fallback_max_days: int = 90,
    ) -> Dict[str, int]:
        """
        Get intelligent dosage limits from stats or fallback.

        Args:
            stats: Drug statistics dict (or None)
            fallback_max_days: Fallback max days if no stats

        Returns:
            Dict with 'max_days', 'typical_days', 'method'
        """
        if not stats:
            # Fallback to conservative limits
            return {
                "max_days": fallback_max_days,
                "typical_days": 30,
                "method": "fallback",
            }

        max_vetted_days = stats.get("max_vetted_days")
        p75_days = stats.get("p75_vetted_days")
        p90_days = stats.get("p90_vetted_days")

        if max_vetted_days:
            # Use historical max + 20% buffer
            max_days = int(float(max_vetted_days) * 1.2)
            # Cap at reasonable limits (1-180 days)
            max_days = max(1, min(max_days, 180))

            typical_days = int(p75_days) if p75_days else int(max_vetted_days * 0.75)

            return {
                "max_days": max_days,
                "typical_days": typical_days,
                "method": "stats",
                "historical_max": int(max_vetted_days),
            }
        else:
            # Stats incomplete, use fallback
            return {
                "max_days": fallback_max_days,
                "typical_days": 30,
                "method": "fallback_no_data",
            }

    def get_adjustment_probability(
        self,
        stats: Optional[Dict[str, Any]],
    ) -> float:
        """
        Get probability this drug typically gets adjusted.

        Args:
            stats: Drug statistics dict (or None)

        Returns:
            Adjustment probability (0.0 to 1.0)
        """
        if not stats:
            return 0.5  # 50% default

        adjustment_rate = stats.get("adjustment_rate")

        if adjustment_rate is not None:
            # adjustment_rate is stored as percentage (0-100)
            return float(adjustment_rate) / 100.0

        return 0.5

    async def load_provider_risk(
        self,
        connection: Any,
        provider_id: int,
        agency_id: int,
    ) -> Optional[Dict[str, Any]]:
        """
        Load provider risk score (Phase 5).

        Args:
            connection: Database connection
            provider_id: Provider ID
            agency_id: Agency ID

        Returns:
            Provider risk dict or None
        """
        try:
            sql = """
                SELECT
                    provider_id,
                    agency_id,
                    total_claims,
                    total_line_items,
                    adjustment_rate,
                    rejection_rate,
                    avg_price_reduction_pct,
                    risk_score,
                    risk_level,
                    frequent_overcharger,
                    suspicious_patterns
                FROM provider_risk_scores
                WHERE provider_id = %s
                  AND agency_id = %s
            """

            if hasattr(connection, "cursor"):
                async with connection.cursor() as cursor:
                    await cursor.execute(sql, (provider_id, agency_id))
                    row = await cursor.fetchone()

                    if not row:
                        logger.debug(f"No risk score for provider {provider_id} at agency {agency_id}")
                        return None

                    columns = [desc[0] for desc in cursor.description]
                    risk_data = dict(zip(columns, row))

                    return risk_data

            else:
                logger.warning(f"Unknown connection type for provider risk loading: {type(connection)}")
                return None

        except Exception as e:
            logger.error(f"Failed to load provider risk: {e}", exc_info=True)
            return None
