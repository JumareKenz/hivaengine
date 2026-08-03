"""
Professional Email Service for HIVA Reports

Sends beautifully formatted HTML emails with report attachments.
Supports Resend API (recommended) and SMTP fallback.
"""
from __future__ import annotations

import logging
import smtplib
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger("hiva.email_service")


class EmailService:
    """
    Professional email service for sending HIVA reports.

    Supports:
    - Resend API (recommended - https://resend.com)
    - SMTP fallback (Gmail, Outlook, custom)
    - Beautiful HTML email templates
    - PDF/Excel attachments
    - Professional HIVA branding
    """

    def __init__(
        self,
        resend_api_key: Optional[str] = None,
        smtp_host: Optional[str] = None,
        smtp_port: int = 587,
        smtp_user: Optional[str] = None,
        smtp_password: Optional[str] = None,
        from_email: Optional[str] = None,
        from_name: str = "HIVA Reports",
    ):
        """
        Initialize email service.

        Resend (recommended):
            resend_api_key: API key from https://resend.com/api-keys
            from_email: verified domain email (e.g., reports@hiva.chat)

        SMTP fallback (Gmail/Outlook/custom):
            smtp_host: "smtp.gmail.com" or "smtp.office365.com"
            smtp_port: 587 (TLS) or 465 (SSL)
            smtp_user: your email address
            smtp_password: app password (not regular password!)

        Environment variables (fallback):
            RESEND_API_KEY, EMAIL_FROM_ADDRESS, EMAIL_FROM_NAME
            SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD
        """
        from app.core.config import settings

        # Resend configuration (priority)
        self.resend_api_key = resend_api_key or settings.__dict__.get("RESEND_API_KEY")
        self.use_resend = bool(self.resend_api_key)

        # SMTP configuration (fallback)
        self.smtp_host = smtp_host or settings.__dict__.get("SMTP_HOST")
        self.smtp_port = smtp_port or settings.__dict__.get("SMTP_PORT", 587)
        self.smtp_user = smtp_user or settings.__dict__.get("SMTP_USER")
        self.smtp_password = smtp_password or settings.__dict__.get("SMTP_PASSWORD")

        # From address
        self.from_email = from_email or settings.__dict__.get("EMAIL_FROM_ADDRESS") or self.smtp_user or "reports@hiva.chat"
        self.from_name = from_name or settings.__dict__.get("EMAIL_FROM_NAME", "HIVA Reports")

        # Check if at least one backend is configured
        self.enabled = self.use_resend or bool(self.smtp_host and self.smtp_user and self.smtp_password)

        if not self.enabled:
            logger.warning(
                "Email service not configured. Set RESEND_API_KEY (recommended) or "
                "SMTP_HOST, SMTP_USER, SMTP_PASSWORD environment variables."
            )
        else:
            backend = "Resend API" if self.use_resend else f"SMTP ({self.smtp_host})"
            logger.info(f"Email service initialized: {backend}")

    def send_report_email(
        self,
        recipients: List[str],
        report_name: str,
        file_path: Path,
        org_units: str,
        periods: str,
        summary: Optional[str] = None,
    ) -> bool:
        """
        Send a professional HIVA report email with attachment.

        Args:
            recipients: List of email addresses
            report_name: Human-readable report name
            file_path: Path to PDF or Excel file
            org_units: Organization units covered
            periods: Time periods covered
            summary: Optional 1-2 sentence summary

        Returns:
            True if sent successfully, False otherwise
        """
        if not self.enabled:
            logger.warning(f"Email service disabled — cannot send to {recipients}")
            return False

        # Try Resend first, fall back to SMTP
        if self.use_resend:
            try:
                return self._send_via_resend(
                    recipients=recipients,
                    report_name=report_name,
                    file_path=file_path,
                    org_units=org_units,
                    periods=periods,
                    summary=summary,
                )
            except Exception as exc:
                logger.error(f"Resend API failed: {exc}")
                # Fall through to SMTP fallback if configured
                if not (self.smtp_host and self.smtp_user and self.smtp_password):
                    return False
                logger.info("Falling back to SMTP...")

        # SMTP fallback or primary
        try:
            return self._send_via_smtp(
                recipients=recipients,
                report_name=report_name,
                file_path=file_path,
                org_units=org_units,
                periods=periods,
                summary=summary,
            )
        except Exception as exc:
            logger.error(f"Failed to send report email: {exc}")
            return False

    def send_email(self, recipients: List[str], subject: str, html_body: str) -> bool:
        """Generic HTML email, no attachment, no DHIS2-report template — for arbitrary
        agent-composed messages (see app/api/v1/portal/notifications.py). Kept separate from
        send_report_email rather than generalizing that method in place, since
        report_scheduler.py's production path already depends on its exact signature/template
        and this shouldn't risk touching that."""
        if not self.enabled:
            logger.warning(f"Email service disabled — cannot send to {recipients}")
            return False

        if self.use_resend:
            try:
                return self._send_html_via_resend(recipients, subject, html_body)
            except Exception as exc:
                logger.error(f"Resend API failed: {exc}")
                if not (self.smtp_host and self.smtp_user and self.smtp_password):
                    return False
                logger.info("Falling back to SMTP...")

        try:
            return self._send_html_via_smtp(recipients, subject, html_body)
        except Exception as exc:
            logger.error(f"Failed to send email: {exc}")
            return False

    def _send_html_via_resend(self, recipients: List[str], subject: str, html_body: str) -> bool:
        import httpx

        payload = {
            "from": f"{self.from_name} <{self.from_email}>",
            "to": recipients,
            "subject": subject,
            "html": html_body,
        }
        response = httpx.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {self.resend_api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=30.0,
        )
        if response.status_code in (200, 201):
            email_id = response.json().get("id", "unknown")
            logger.info(f"Email sent via Resend to {recipients} (id: {email_id})")
            return True
        logger.error(f"Resend API error {response.status_code}: {response.text}")
        raise Exception(f"Resend API returned {response.status_code}")

    def _send_html_via_smtp(self, recipients: List[str], subject: str, html_body: str) -> bool:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = f"{self.from_name} <{self.from_email}>"
        msg["To"] = ", ".join(recipients)
        msg.attach(MIMEText(html_body, "html", "utf-8"))

        with smtplib.SMTP(self.smtp_host, self.smtp_port) as server:
            server.starttls()
            server.login(self.smtp_user, self.smtp_password)
            server.send_message(msg)

        logger.info(f"Email sent via SMTP to {recipients}")
        return True

    def _send_via_resend(
        self,
        recipients: List[str],
        report_name: str,
        file_path: Path,
        org_units: str,
        periods: str,
        summary: Optional[str],
    ) -> bool:
        """Send email via Resend API."""
        import httpx
        import base64

        # Generate HTML body
        html_body = self._generate_html_template(
            report_name=report_name,
            org_units=org_units,
            periods=periods,
            summary=summary,
            filename=file_path.name,
        )

        # Read and encode attachment
        with open(file_path, "rb") as f:
            file_content = base64.b64encode(f.read()).decode()

        # Prepare Resend payload
        payload = {
            "from": f"{self.from_name} <{self.from_email}>",
            "to": recipients,
            "subject": f"HIVA Report: {report_name}",
            "html": html_body,
            "attachments": [
                {
                    "filename": file_path.name,
                    "content": file_content,
                }
            ],
        }

        # Send via Resend API
        response = httpx.post(
            "https://api.resend.com/emails",
            headers={
                "Authorization": f"Bearer {self.resend_api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=30.0,
        )

        if response.status_code in (200, 201):
            email_id = response.json().get("id", "unknown")
            logger.info(f"Report email sent via Resend to {recipients}: {report_name} (id: {email_id})")
            return True
        else:
            logger.error(f"Resend API error {response.status_code}: {response.text}")
            raise Exception(f"Resend API returned {response.status_code}")

    def _send_via_smtp(
        self,
        recipients: List[str],
        report_name: str,
        file_path: Path,
        org_units: str,
        periods: str,
        summary: Optional[str],
    ) -> bool:
        """Send email via SMTP."""
        # Create message
        msg = MIMEMultipart("alternative")
        msg["Subject"] = f"HIVA Report: {report_name}"
        msg["From"] = f"{self.from_name} <{self.from_email}>"
        msg["To"] = ", ".join(recipients)

        # Generate HTML email body
        html_body = self._generate_html_template(
            report_name=report_name,
            org_units=org_units,
            periods=periods,
            summary=summary,
            filename=file_path.name,
        )

        # Attach HTML body
        html_part = MIMEText(html_body, "html", "utf-8")
        msg.attach(html_part)

        # Attach report file
        with open(file_path, "rb") as f:
            attachment = MIMEApplication(f.read(), _subtype=file_path.suffix[1:])
            attachment.add_header(
                "Content-Disposition",
                "attachment",
                filename=file_path.name,
            )
            msg.attach(attachment)

        # Send via SMTP
        with smtplib.SMTP(self.smtp_host, self.smtp_port) as server:
            server.starttls()
            server.login(self.smtp_user, self.smtp_password)
            server.send_message(msg)

        logger.info(f"Report email sent via SMTP to {recipients}: {report_name}")
        return True

    def _generate_html_template(
        self,
        report_name: str,
        org_units: str,
        periods: str,
        summary: Optional[str],
        filename: str,
    ) -> str:
        """
        Generate a beautiful, professional HTML email template.

        Features:
        - Hayok Medicare / HIVA branding and colors
        - Mobile-responsive design
        - Professional typography
        - Clear call-to-action
        """
        summary_html = ""
        if summary:
            summary_html = f"""
            <div style="background-color: #F0F5F2; border-left: 4px solid #C8A46E; padding: 16px 18px; border-radius: 4px; margin: 24px 0;">
                <p style="margin: 0; color: #2C2C2C; line-height: 1.6; font-size: 14px;">
                    {summary}
                </p>
            </div>
            """

        return f"""
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{report_name}</title>
</head>
<body style="margin: 0; padding: 0; font-family: Arial, Helvetica, sans-serif; background-color: #F5F2EC;">
    <table cellpadding="0" cellspacing="0" border="0" width="100%" style="background-color: #F5F2EC; padding: 40px 0;">
        <tr>
            <td align="center">
                <!-- Main container -->
                <table cellpadding="0" cellspacing="0" border="0" width="600" style="background-color: #ffffff; border-radius: 12px; box-shadow: 0 2px 8px rgba(0,0,0,0.08);">

                    <!-- Header with HIVA/Hayok Medicare branding -->
                    <tr>
                        <td style="background: #1A5C38; padding: 32px; border-radius: 12px 12px 0 0;">
                            <div style="color: #C8A46E; font-size: 12px; font-weight: bold; letter-spacing: 0.5px; margin-bottom: 8px;">
                                HAYOK MEDICARE — PUBLIC HEALTH INTELLIGENCE
                            </div>
                            <h1 style="margin: 0; color: #ffffff; font-size: 28px; font-weight: 600; font-family: Georgia, serif; letter-spacing: -0.5px;">
                                HIVA Report
                            </h1>
                            <p style="margin: 8px 0 0 0; color: rgba(255,255,255,0.85); font-size: 13px;">
                                Hayok Intelligent Virtual Assistant
                            </p>
                        </td>
                    </tr>

                    <!-- Content -->
                    <tr>
                        <td style="padding: 40px;">

                            <h2 style="margin: 0 0 16px 0; color: #1A5C38; font-size: 22px; font-weight: 600; font-family: Georgia, serif;">
                                {report_name}
                            </h2>

                            <p style="margin: 0 0 24px 0; color: #2C2C2C; font-size: 15px; line-height: 1.8;">
                                Your scheduled HIVA report is ready. This report provides comprehensive analytics
                                and insights for the selected indicators and time periods.
                            </p>

                            {summary_html}

                            <!-- Report details -->
                            <table cellpadding="0" cellspacing="0" border="0" width="100%" style="margin: 24px 0;">
                                <tr>
                                    <td width="120" style="padding: 12px 0; vertical-align: top;">
                                        <strong style="color: #1A5C38; font-size: 14px;">Coverage:</strong>
                                    </td>
                                    <td style="padding: 12px 0; color: #2C2C2C; font-size: 14px; line-height: 1.5;">
                                        {org_units}
                                    </td>
                                </tr>
                                <tr>
                                    <td width="120" style="padding: 12px 0; vertical-align: top;">
                                        <strong style="color: #1A5C38; font-size: 14px;">Period:</strong>
                                    </td>
                                    <td style="padding: 12px 0; color: #2C2C2C; font-size: 14px; line-height: 1.5;">
                                        {periods}
                                    </td>
                                </tr>
                                <tr>
                                    <td width="120" style="padding: 12px 0; vertical-align: top;">
                                        <strong style="color: #1A5C38; font-size: 14px;">Attachment:</strong>
                                    </td>
                                    <td style="padding: 12px 0; color: #2C2C2C; font-size: 14px; line-height: 1.5;">
                                        {filename}
                                    </td>
                                </tr>
                            </table>

                            <!-- Download button -->
                            <div style="margin: 32px 0 24px 0;">
                                <p style="margin: 0 0 12px 0; color: #2C2C2C; font-size: 14px;">
                                    📎 The full report is attached to this email. You can open it directly
                                    from your email client or download it for offline access.
                                </p>
                            </div>

                            <!-- Divider -->
                            <div style="height: 1px; background-color: #D4E4DA; margin: 32px 0;"></div>

                            <!-- Footer info -->
                            <p style="margin: 0; color: #6B6B6B; font-size: 13px; line-height: 1.6;">
                                This is an automated report generated by HIVA. For enquiries, contact Hayok Medicare
                                at <a href="https://hayokmedicare.ng" style="color: #1A5C38; text-decoration: none;">hayokmedicare.ng</a>
                            </p>

                        </td>
                    </tr>

                    <!-- Footer -->
                    <tr>
                        <td style="background-color: #1A5C38; padding: 24px; border-radius: 0 0 12px 12px; text-align: center;">
                            <p style="margin: 0 0 8px 0; color: #C8A46E; font-size: 13px; font-weight: bold;">
                                HIVA — Hayok Intelligent Virtual Assistant
                            </p>
                            <p style="margin: 0; color: rgba(255,255,255,0.85); font-size: 12px;">
                                Powered by Hayok Medicare | hayokmedicare.ng
                            </p>
                        </td>
                    </tr>

                </table>
            </td>
        </tr>
    </table>
</body>
</html>
        """.strip()


# Global instance
_email_service: Optional[EmailService] = None


def get_email_service() -> EmailService:
    """Get the global email service instance."""
    global _email_service
    if _email_service is None:
        _email_service = EmailService()
    return _email_service
