"""
Generic outbound-notification route — added specifically so the orchestrator's Reporting Agent
(services/ai/orchestrator/app/tools/connectors/reporting.py) has a real, non-DHIS2-specific way
to send an email, instead of either reimplementing email sending in the orchestrator or misusing
test_report.py's DHIS2-report-shaped route (org_units/periods/indicators — vocabulary a
domain-agnostic agent must never depend on).

Wraps app/services/email_service.py's new generic `send_email` method; the existing
`send_report_email` (used by report_scheduler.py's production scheduled-report path) is
untouched.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, EmailStr, Field

from app.api.v1.agency.auth import OrgUser, require_org_member

router = APIRouter()


class SendEmailRequest(BaseModel):
    recipients: list[EmailStr] = Field(..., min_length=1, max_length=50)
    subject: str = Field(..., min_length=1, max_length=255)
    body_html: str = Field(..., min_length=1, max_length=100_000)


class SendEmailResponse(BaseModel):
    success: bool
    error: str | None = None


@router.post("/notifications/email", response_model=SendEmailResponse)
async def send_email(
    body: SendEmailRequest,
    user: OrgUser = Depends(require_org_member),
) -> SendEmailResponse:
    """Auth: X-API-Key (org key) or Authorization: Bearer <RS256 JWT> — same as every other
    portal route (require_org_member)."""
    from app.services.email_service import get_email_service

    service = get_email_service()
    if not service.enabled:
        return SendEmailResponse(success=False, error="Email service is not configured on this deployment.")

    ok = service.send_email(recipients=body.recipients, subject=body.subject, html_body=body.body_html)
    return SendEmailResponse(success=ok, error=None if ok else "Failed to send email — see service logs.")
