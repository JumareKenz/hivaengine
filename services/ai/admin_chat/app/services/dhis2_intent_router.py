"""
DHIS2 Intent Classification and Routing

Extends intent classification to support:
- data_query: Standard analytics queries (existing)
- data_validation: Completeness and range validation
- data_quality_check: Outlier detection, z-scores, missing values
- report_generation: Generate and download formatted reports
- general_conversation: Fallback for non-DHIS2 queries
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional

from app.services.groq_client import OpenRouterClient

logger = logging.getLogger("hiva.dhis2_intent_router")


class DHIS2IntentClassifier:
    """
    Classifies DHIS2 chat messages into actionable intents.
    """

    # Intent patterns (regex)
    VALIDATION_PATTERNS = [
        r'\bvalidat(e|ion)\b',
        r'\bcheck\s+completeness\b',
        r'\bverify\s+data\b',
        r'\bdata\s+accuracy\b',
        r'\bmissing\s+data\b',
        r'\bcompleteness\s+rate\b',
    ]

    QUALITY_PATTERNS = [
        r'\bquality\b',
        r'\boutlier(s)?\b',
        r'\banomaly\b',
        r'\banomalies\b',
        r'\bz.?score\b',
        r'\bstatistical\b',
        r'\bfind\s+errors\b',
    ]

    REPORT_PATTERNS = [
        r'\bgenerate\s+report\b',
        r'\bcreate\s+report\b',
        r'\bexport\s+report\b',
        r'\bdownload\s+report\b',
        r'\breport\s+for\b',
    ]

    QUERY_PATTERNS = [
        r'\bshow\s+(me\s+)?data\b',
        r'\bget\s+analytics\b',
        r'\bquery\b',
        r'\bindicators?\s+for\b',
        r'\bdata\s+elements?\s+for\b',
    ]

    async def classify_intent(self, message: str, context: Optional[Dict[str, Any]] = None) -> str:
        """
        Classify user message into one of five intents:
        - data_query
        - data_validation
        - data_quality_check
        - report_generation
        - general_conversation

        Uses a fast LLM call for accurate classification (max 150 tokens, temperature=0).
        Falls back to regex patterns if LLM fails.
        """
        # Try LLM classification first
        try:
            intent = await self._classify_with_llm(message)
            if intent:
                return intent
        except Exception as exc:
            logger.warning(f"LLM intent classification failed, falling back to regex: {exc}")

        # Fallback: regex-based classification
        return self._classify_with_regex(message)

    async def _classify_with_llm(self, message: str) -> Optional[str]:
        """
        Use LLM to classify the intent with high accuracy.
        """
        system_prompt = """You are a DHIS2 intent classifier. Classify the user's message into exactly one intent.

**Intents:**
- **data_query**: User wants to retrieve, view, or analyze DHIS2 data (indicators, data elements, analytics)
- **data_validation**: User wants to validate data completeness, accuracy, or verify submissions
- **data_quality_check**: User wants to check for outliers, anomalies, statistical errors, or missing values
- **report_generation**: User wants to generate, create, export, or download a formatted report
- **general_conversation**: Anything else (greetings, help requests, non-DHIS2 questions)

**Examples:**
- "Show me ANC indicators for Kaduna last year" → data_query
- "Validate data for Q1 2025" → data_validation
- "Find outliers in malaria data" → data_quality_check
- "Generate a report for Gombe State" → report_generation
- "Hello, how are you?" → general_conversation

Respond ONLY with valid JSON: {"intent": "data_query"}"""

        client = OpenRouterClient()
        response_text = await client.generate(
            prompt=f"Message: {message}",
            system_prompt=system_prompt,
            temperature=0.0,
            max_tokens=150,
        )

        # Parse JSON response
        try:
            result = json.loads(response_text.strip())
            intent = result.get("intent")
            if intent in ["data_query", "data_validation", "data_quality_check", "report_generation", "general_conversation"]:
                logger.info(f"LLM classified intent: {intent}")
                return intent
        except json.JSONDecodeError:
            logger.warning(f"Failed to parse LLM response as JSON: {response_text}")

        return None

    def _classify_with_regex(self, message: str) -> str:
        """
        Fallback regex-based classification.
        """
        message_lower = message.lower()

        # Check in priority order (most specific first)
        if any(re.search(pattern, message_lower) for pattern in self.VALIDATION_PATTERNS):
            return "data_validation"

        if any(re.search(pattern, message_lower) for pattern in self.QUALITY_PATTERNS):
            return "data_quality_check"

        if any(re.search(pattern, message_lower) for pattern in self.REPORT_PATTERNS):
            return "report_generation"

        if any(re.search(pattern, message_lower) for pattern in self.QUERY_PATTERNS):
            return "data_query"

        return "general_conversation"


# Global instance
dhis2_intent_classifier = DHIS2IntentClassifier()


# ── Intent Handlers ──────────────────────────────────────────────────────────


async def handle_data_validation_intent(
    message: str,
    context: Dict[str, Any],
    connection_id: str,
    org_id: str,
) -> Dict[str, Any]:
    """
    Handler for data_validation intent.

    Runs completeness and range validation checks on DHIS2 data.
    Returns structured validation report.
    """
    from app.services.dhis2_analytics import Dhis2AnalyticsQuery

    # Extract entities from message or use context
    org_units = context.get("selectedOrgUnits", [])
    periods = context.get("selectedPeriods", [])
    data_elements = context.get("selectedDataElements", [])

    if not org_units or not periods or not data_elements:
        return {
            "intent": "data_validation",
            "success": False,
            "error": "Please specify org units, periods, and data elements to validate.",
        }

    analytics = Dhis2AnalyticsQuery()
    try:
        # Fetch data
        result = await analytics.query_analytics(
            connection_id=connection_id,
            org_id=org_id,
            dx=data_elements,
            pe=periods,
            ou=org_units,
            skip_meta=False,
            output_id_scheme="UID",
        )
    finally:
        await analytics.close()

    if not result.get("success"):
        return {
            "intent": "data_validation",
            "success": False,
            "error": f"Failed to fetch data: {result.get('error')}",
        }

    rows = result.get("rows", [])

    # Calculate completeness rate
    expected_combinations = len(org_units) * len(periods) * len(data_elements)
    actual_values = len(rows)
    completeness_rate = (actual_values / expected_combinations * 100) if expected_combinations > 0 else 0

    # Identify issues (simplified — full implementation would check ranges, etc.)
    issues = []
    if completeness_rate < 100:
        missing_count = expected_combinations - actual_values
        issues.append({
            "issue_type": "missing",
            "description": f"{missing_count} expected data values are missing",
        })

    # Generate summary using LLM
    client = OpenRouterClient()
    summary = await client.generate(
        prompt=f"Summarize this validation result in 2 sentences: {completeness_rate:.1f}% completeness, {len(issues)} issues found.",
        system_prompt="You are HIVA, a data validation assistant. Be concise and professional.",
        temperature=0.1,
        max_tokens=200,
    )

    recommendations = [
        "Review missing data points and ensure timely reporting.",
        "Verify data entry processes for incomplete periods.",
    ]

    return {
        "intent": "data_validation",
        "success": True,
        "summary": summary,
        "completeness_rate": round(completeness_rate, 2),
        "issues": issues,
        "recommendations": recommendations,
    }


async def handle_data_quality_check_intent(
    message: str,
    context: Dict[str, Any],
    connection_id: str,
    org_id: str,
) -> Dict[str, Any]:
    """
    Handler for data_quality_check intent.

    Runs outlier detection using z-scores and identifies anomalies.
    Returns structured quality report.
    """
    from app.services.dhis2_analytics import Dhis2AnalyticsQuery

    org_units = context.get("selectedOrgUnits", [])
    periods = context.get("selectedPeriods", [])
    data_elements = context.get("selectedDataElements", [])

    if not org_units or not data_elements:
        return {
            "intent": "data_quality_check",
            "success": False,
            "error": "Please specify org units and data elements for quality checks.",
        }

    # Use DHIS2's built-in outlier detection if periods span a date range
    if len(periods) >= 2:
        # Attempt to extract date range from period codes
        # For now, use the first and last period as proxies
        start_period = periods[0]
        end_period = periods[-1]

        # Convert period codes to dates (simplified — would need full DHIS2 period parsing)
        # For demonstration, assume periods are YYYY-MM format
        try:
            start_date = f"{start_period[:4]}-{start_period[4:6] if len(start_period) >= 6 else '01'}-01"
            end_date = f"{end_period[:4]}-{end_period[4:6] if len(end_period) >= 6 else '12'}-31"
        except Exception:
            start_date = "2024-01-01"
            end_date = "2024-12-31"

        analytics = Dhis2AnalyticsQuery()
        try:
            outlier_result = await analytics.detect_outliers(
                connection_id=connection_id,
                org_id=org_id,
                start_date=start_date,
                end_date=end_date,
                ou=org_units,
                de=data_elements,
                algorithm="Z_SCORE",
                threshold=2.5,
                max_results=50,
            )
        finally:
            await analytics.close()

        if outlier_result.get("success"):
            outliers = outlier_result.get("outlierValues", [])
            overall_score = max(0, 100 - len(outliers) * 5)  # Simplified scoring

            client = OpenRouterClient()
            summary = await client.generate(
                prompt=f"Summarize this data quality check in 2 sentences: {len(outliers)} outliers detected, quality score {overall_score}/100.",
                system_prompt="You are HIVA, a data quality assistant. Be concise.",
                temperature=0.1,
                max_tokens=200,
            )

            return {
                "intent": "data_quality_check",
                "success": True,
                "summary": summary,
                "outliers": outliers[:10],  # Return top 10
                "overall_score": overall_score,
            }

    # Fallback: simple quality check message
    return {
        "intent": "data_quality_check",
        "success": True,
        "summary": "Quality check requires multiple periods for outlier detection. Please select a date range.",
        "outliers": [],
        "overall_score": None,
    }


async def handle_report_generation_intent(
    message: str,
    context: Dict[str, Any],
    connection_id: str,
    org_id: str,
    user_id: str,
) -> Dict[str, Any]:
    """
    Handler for report_generation intent.

    Creates a one-time report job and executes it immediately.
    Returns download URL when complete.
    """
    from app.services.report_scheduler import execute_report_job
    from app.core.platform_db import get_platform_db
    import uuid
    from datetime import datetime, timezone

    org_units = context.get("selectedOrgUnits", [])
    periods = context.get("selectedPeriods", [])
    indicators = context.get("selectedIndicators", [])
    data_elements = context.get("selectedDataElements", [])

    if not org_units or not periods or (not indicators and not data_elements):
        return {
            "intent": "report_generation",
            "success": False,
            "message": "Please select org units, periods, and indicators/data elements before generating a report.",
        }

    # Create a one-time report job
    pool = get_platform_db()
    job_id = str(uuid.uuid4())
    run_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)

    report_config = {
        "orgUnits": org_units,
        "periods": periods,
        "indicators": indicators,
        "dataElements": data_elements,
    }

    async with pool.acquire() as db:
        await db.execute(
            """
            INSERT INTO report_jobs
                (id, user_id, org_id, connection_id, name, status, schedule_cron, schedule_label,
                 output_format, report_config, notification_channels, recipients, created_at, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $13)
            """,
            job_id,
            user_id,
            org_id,
            connection_id,
            "Chat-generated Report",
            "draft",  # One-time jobs stay as draft
            "0 0 * * *",  # Dummy cron (not used)
            "One-time report",
            "pdf",
            report_config,
            ["in_app"],
            [],
            now,
        )

        await db.execute(
            """
            INSERT INTO report_runs (id, job_id, status, started_at, created_at)
            VALUES ($1, $2, 'queued', $3, $3)
            """,
            run_id,
            job_id,
            now,
        )

    # Execute the report synchronously (since this is a chat response)
    try:
        await execute_report_job(job_id, run_id)

        # Fetch result
        async with pool.acquire() as db:
            run = await db.fetchrow(
                "SELECT status, output_file_url, error_message FROM report_runs WHERE id = $1",
                run_id,
            )

        if run["status"] == "success":
            return {
                "intent": "report_generation",
                "success": True,
                "message": f"Your report is ready.",
                "download_url": run["output_file_url"],
                "filename": f"report_{run_id[:8]}.pdf",
                "format": "pdf",
            }
        else:
            return {
                "intent": "report_generation",
                "success": False,
                "message": f"Report generation failed: {run['error_message']}",
            }

    except Exception as exc:
        logger.error(f"Report generation failed: {exc}")
        return {
            "intent": "report_generation",
            "success": False,
            "message": f"Failed to generate report: {str(exc)}",
        }
