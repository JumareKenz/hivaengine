"""
Test endpoint for report generation and email delivery.

POST /api/v1/portal/reports/test
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.api.v1.agency.auth import OrgUser, require_org_member
from app.core.platform_db import get_platform_db, is_platform_db_available

logger = logging.getLogger("hiva.portal.test_report")

router = APIRouter()


class TestReportRequest(BaseModel):
    connection_id: str = Field(..., description="DHIS2 connection ID")
    org_units: List[str] = Field(..., min_length=1, description="Org unit UIDs")
    periods: List[str] = Field(..., min_length=1, description="Period codes (e.g., ['2025Q1'])")
    indicators: List[str] = Field(default_factory=list, description="Indicator UIDs")
    data_elements: List[str] = Field(default_factory=list, description="Data element UIDs")
    output_format: str = Field("pdf", description="pdf | excel")
    send_email: bool = Field(False, description="Send via email (requires SMTP config)")
    email_recipients: List[str] = Field(default_factory=list, description="Email addresses")


class TestReportResponse(BaseModel):
    success: bool
    message: str
    file_url: Optional[str] = None
    email_sent: bool = False
    error: Optional[str] = None


@router.post(
    "/reports/test",
    response_model=TestReportResponse,
    summary="Test report generation and email delivery",
)
async def test_report(
    body: TestReportRequest,
    user: OrgUser = Depends(require_org_member),
) -> TestReportResponse:
    """
    Generate a test report immediately and optionally email it.

    This endpoint bypasses the scheduler and generates a report synchronously.
    Perfect for testing DHIS2 data, PDF/Excel generation, and email delivery.

    **Example:**
    ```json
    {
      "connection_id": "52d9332c-b656-4c64-bc9b-c730ffa7c244",
      "org_units": ["MkrYwuQL001"],
      "periods": ["2025Q1"],
      "indicators": ["DD480KjzWyI"],
      "output_format": "pdf",
      "send_email": true,
      "email_recipients": ["admin@example.com"]
    }
    ```
    """
    try:
        from app.services.dhis2_analytics import Dhis2AnalyticsQuery
        from app.services.groq_client import OpenRouterClient
        from app.services.email_service import get_email_service
        from datetime import datetime, timezone
        from pathlib import Path
        import uuid

        # Validate inputs
        dx = body.indicators + body.data_elements
        if not dx:
            return TestReportResponse(
                success=False,
                message="No indicators or data elements provided",
                error="Please provide at least one indicator or data element",
            )

        # Step 1: Fetch DHIS2 data
        logger.info(f"Test report: Fetching DHIS2 data for {len(dx)} dx, {len(body.periods)} periods")

        analytics = Dhis2AnalyticsQuery()
        try:
            result = await analytics.query_analytics(
                connection_id=body.connection_id,
                org_id=user.org_id,
                dx=dx,
                pe=body.periods,
                ou=body.org_units,
                skip_meta=False,
                output_id_scheme="UID",
            )
        finally:
            await analytics.close()

        if not result.get("success"):
            return TestReportResponse(
                success=False,
                message="DHIS2 query failed",
                error=result.get("error", "Unknown error"),
            )

        rows = result.get("rows", [])
        metadata = result.get("metadata", {})

        logger.info(f"DHIS2 returned {len(rows)} data rows")

        # Step 2: Generate LLM narrative
        system_prompt = """You are HIVA, a professional public health reporting assistant for Nigeria.

Generate a structured analytical report from the provided DHIS2 data.

Include these sections:
1. **Executive Summary** (2–3 sentences summarizing the most important findings)
2. **Key Findings** (bullet list of the 3–5 most significant data points)
3. **Trend Analysis** (identify patterns across periods if multiple periods are present)
4. **Recommendations** (2–3 actionable recommendations based on the data)

Use professional public health language. Base all statements on the provided data — do not invent figures.
Cite specific indicator names and org unit names when referencing data points."""

        import json
        data_summary = {
            "row_count": len(rows),
            "periods": body.periods,
            "org_units": [metadata.get("items", {}).get(ou, {}).get("name", ou) for ou in body.org_units],
            "indicators": [metadata.get("items", {}).get(ind, {}).get("name", ind) for ind in dx],
            "sample_rows": rows[:20],
        }

        user_message = f"Generate a test report from this DHIS2 data:\n\n{json.dumps(data_summary, indent=2)}"

        client = OpenRouterClient()
        narrative = await client.generate(
            prompt=user_message,
            system_prompt=system_prompt,
            temperature=0.1,
            max_tokens=2000,
        )

        logger.info(f"LLM generated {len(narrative)} character narrative")

        # Step 3: Generate file
        output_dir = Path("/opt/hiva/output/reports")
        output_dir.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        test_id = str(uuid.uuid4())[:8]
        filename_base = f"test_report_{timestamp}_{test_id}"

        if body.output_format == "pdf":
            output_path = output_dir / f"{filename_base}.pdf"
            from app.services.report_scheduler import _generate_pdf
            _generate_pdf(
                output_path=output_path,
                title="Test DHIS2 Report",
                org_units=", ".join([metadata.get("items", {}).get(ou, {}).get("name", ou) for ou in body.org_units[:3]]),
                periods=", ".join(body.periods[:3]),
                narrative=narrative,
                rows=rows,
                headers=result.get("headers", []),
                metadata=metadata,
            )
        else:
            output_path = output_dir / f"{filename_base}.xlsx"
            from app.services.report_scheduler import _generate_excel
            _generate_excel(
                output_path=output_path,
                title="Test DHIS2 Report",
                narrative=narrative,
                rows=rows,
                headers=result.get("headers", []),
                metadata=metadata,
            )

        logger.info(f"Test report file generated: {output_path}")

        # Step 4: Send email if requested
        email_sent = False
        if body.send_email and body.email_recipients:
            email_service = get_email_service()

            summary = narrative[:200].strip() + "..." if len(narrative) > 200 else narrative.strip()

            email_sent = email_service.send_report_email(
                recipients=body.email_recipients,
                report_name="Test DHIS2 Report",
                file_path=output_path,
                org_units=", ".join([metadata.get("items", {}).get(ou, {}).get("name", ou) for ou in body.org_units[:3]]),
                periods=", ".join(body.periods[:3]),
                summary=summary,
            )

        return TestReportResponse(
            success=True,
            message=f"Test report generated successfully ({body.output_format.upper()}, {len(rows)} data rows)",
            file_url=f"/api/v1/portal/reports/test/{output_path.name}",
            email_sent=email_sent,
        )

    except Exception as exc:
        logger.error(f"Test report generation failed: {exc}")
        return TestReportResponse(
            success=False,
            message="Test report generation failed",
            error=str(exc),
        )
