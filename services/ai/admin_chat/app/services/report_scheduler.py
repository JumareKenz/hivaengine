"""
HIVA Agent Report Scheduler Service

Manages scheduled report job execution:
- Registers active jobs with APScheduler on startup
- Executes jobs on their cron schedule
- Fetches DHIS2 data + generates LLM narrative + assembles PDF/Excel
- Sends notifications via configured channels
- Idempotency guards prevent duplicate concurrent runs
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("hiva.report_scheduler")

# APScheduler instance (initialized on first call to initialize_report_scheduler)
_scheduler: Optional[Any] = None
_scheduler_started = False


def initialize_report_scheduler():
    """
    Initialize the APScheduler instance.
    Called once during FastAPI lifespan startup.
    """
    global _scheduler, _scheduler_started

    if _scheduler is not None:
        logger.warning("Report scheduler already initialized")
        return _scheduler

    try:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler
    except ImportError:
        logger.error("APScheduler not installed — report scheduler disabled")
        return None

    _scheduler = AsyncIOScheduler(timezone="UTC")
    _scheduler.start()
    _scheduler_started = True
    logger.info("Report scheduler initialized")
    return _scheduler


def get_report_scheduler():
    """Get the global scheduler instance."""
    return _scheduler


async def recover_schedules(platform_pool):
    """
    On startup, load all active jobs from the database and register them with APScheduler.
    This is called from main.py lifespan startup.
    """
    if _scheduler is None:
        logger.warning("Scheduler not initialized — skipping schedule recovery")
        return

    try:
        async with platform_pool.acquire() as db:
            rows = await db.fetch(
                """
                SELECT id, schedule_cron
                FROM report_jobs
                WHERE status = 'active'
                """
            )

        for row in rows:
            job_id = row["id"]
            cron = row["schedule_cron"]
            register_job_task(job_id, cron)

        logger.info(f"Recovered {len(rows)} active report jobs into scheduler")

    except Exception as exc:
        logger.error(f"Failed to recover report schedules: {exc}")


def register_job_task(job_id: str, schedule_cron: str):
    """
    Register a cron task for the given job ID.
    If a task with this job_id already exists, it is replaced.
    """
    if _scheduler is None:
        logger.warning(f"Scheduler not initialized — cannot register job {job_id}")
        return

    try:
        from apscheduler.triggers.cron import CronTrigger
    except ImportError:
        logger.error("APScheduler not installed — cannot register job")
        return

    try:
        trigger = CronTrigger.from_crontab(schedule_cron)
        _scheduler.add_job(
            _execute_job_wrapper,
            trigger=trigger,
            args=[job_id],
            id=f"report_job_{job_id}",
            name=f"Report job {job_id}",
            replace_existing=True,
        )
        logger.info(f"Registered report job {job_id} with cron: {schedule_cron}")
    except Exception as exc:
        logger.error(f"Failed to register job {job_id}: {exc}")


def cancel_job_task(job_id: str):
    """
    Cancel the scheduled task for the given job ID.
    Called when a job is deleted or set to paused/draft status.
    """
    if _scheduler is None:
        return

    task_id = f"report_job_{job_id}"
    try:
        _scheduler.remove_job(task_id)
        logger.info(f"Cancelled scheduled task for job {job_id}")
    except Exception as exc:
        logger.debug(f"Task {task_id} not found (may not be scheduled): {exc}")


def _execute_job_wrapper(job_id: str):
    """
    Wrapper to bridge sync APScheduler callback to async executeReportJob.
    Creates a new event loop run for async execution.
    """
    asyncio.create_task(_execute_job_async(job_id))


async def _execute_job_async(job_id: str):
    """
    Async wrapper that fetches job config and delegates to executeReportJob.
    """
    from app.core.platform_db import get_platform_db

    pool = get_platform_db()
    if not pool:
        logger.error(f"Platform DB unavailable — cannot execute job {job_id}")
        return

    async with pool.acquire() as db:
        job = await db.fetchrow(
            """
            SELECT
                id, user_id, org_id, connection_id, name, output_format,
                report_config, notification_channels, recipients, schedule_cron
            FROM report_jobs
            WHERE id = $1 AND status = 'active'
            """,
            job_id,
        )

    if not job:
        logger.warning(f"Job {job_id} not found or not active — skipping execution")
        return

    # Create a run record automatically
    run_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)

    async with pool.acquire() as db:
        await db.execute(
            """
            INSERT INTO report_runs (id, job_id, status, started_at, created_at)
            VALUES ($1, $2, 'queued', $3, $3)
            """,
            run_id,
            job_id,
            now,
        )

    await execute_report_job(job_id, run_id)


def execute_report_job_async(job_id: str, run_id: str):
    """
    Queue a report job for immediate async execution (called from POST /jobs/:id/run).
    """
    asyncio.create_task(execute_report_job(job_id, run_id))


async def execute_report_job(job_id: str, run_id: str):
    """
    Execute a report job:
    1. Guard against duplicate concurrent runs
    2. Update run status to 'running'
    3. Fetch DHIS2 analytics data
    4. Generate LLM narrative
    5. Assemble PDF or Excel file
    6. Save file and update run status to 'success'
    7. Update job's last_run_at, last_run_status, next_run_at
    8. Send notifications

    This function is idempotent: if a run with status='running' already exists, it returns without creating a duplicate.
    """
    from app.core.platform_db import get_platform_db
    from app.services.dhis2_analytics import Dhis2AnalyticsQuery
    from app.services.groq_client import OpenRouterClient

    pool = get_platform_db()
    start_time = time.time()

    try:
        # ── Step 1: Idempotency guard ─────────────────────────────────────────────

        async with pool.acquire() as db:
            # Check if there's already a running run for this job
            existing_running = await db.fetchval(
                """
                SELECT id FROM report_runs
                WHERE job_id = $1 AND status = 'running' AND id != $2
                """,
                job_id,
                run_id,
            )

        if existing_running:
            logger.warning(
                f"Job {job_id} already has a running execution (run {existing_running}) — skipping duplicate"
            )
            # Mark this run as failed with a note
            async with pool.acquire() as db:
                await db.execute(
                    """
                    UPDATE report_runs
                    SET status = 'failed',
                        error_message = 'Duplicate run skipped (another run already in progress)',
                        completed_at = NOW()
                    WHERE id = $1
                    """,
                    run_id,
                )
            return

        # ── Step 2: Update run and job status to 'running' ───────────────────────

        now = datetime.now(timezone.utc)

        async with pool.acquire() as db:
            await db.execute(
                """
                UPDATE report_runs
                SET status = 'running', started_at = $1
                WHERE id = $2
                """,
                now,
                run_id,
            )

            await db.execute(
                """
                UPDATE report_jobs
                SET last_run_status = 'running', last_run_at = $1
                WHERE id = $2
                """,
                now,
                job_id,
            )

        # ── Step 3: Fetch job config ──────────────────────────────────────────────

        async with pool.acquire() as db:
            job = await db.fetchrow(
                """
                SELECT
                    id, user_id, org_id, connection_id, name, output_format,
                    report_config, notification_channels, recipients, schedule_cron
                FROM report_jobs
                WHERE id = $1
                """,
                job_id,
            )

        if not job:
            raise Exception(f"Job {job_id} not found")

        # Parse JSONB fields if they're strings
        import json
        config = json.loads(job["report_config"]) if isinstance(job["report_config"], str) else job["report_config"]
        org_units = config.get("orgUnits", [])
        periods = config.get("periods", [])
        indicators = config.get("indicators", [])
        data_elements = config.get("dataElements", [])

        # Merge dx dimension
        dx = indicators + data_elements

        if not dx:
            raise Exception("No indicators or data elements configured")
        if not periods:
            raise Exception("No periods configured")
        if not org_units:
            raise Exception("No org units configured")

        logger.info(
            f"Executing report job {job_id} (run {run_id}): "
            f"{len(dx)} dx, {len(periods)} periods, {len(org_units)} org units"
        )

        # ── Step 4: Fetch DHIS2 data ──────────────────────────────────────────────

        analytics = Dhis2AnalyticsQuery()
        try:
            result = await analytics.query_analytics(
                connection_id=job["connection_id"],
                org_id=job["org_id"],
                dx=dx,
                pe=periods,
                ou=org_units,
                skip_meta=False,
                output_id_scheme="UID",
            )
        finally:
            await analytics.close()

        if not result.get("success"):
            raise Exception(f"DHIS2 query failed: {result.get('error')}")

        rows = result.get("rows", [])
        metadata = result.get("metadata", {})

        logger.info(f"DHIS2 returned {len(rows)} data rows")

        # ── Step 5: Generate LLM narrative ────────────────────────────────────────

        system_prompt = """You are HIVA (Hayok Intelligent Virtual Assistant), a Public Health Intelligence Agent built by Hayok Medicare — Nigeria's leading health-tech company.

Generate a comprehensive, structured analytical report from the provided DHIS2 data. This report must be ready for official submission to government health officers and NGO partners.

**IDENTITY & BRANDING:**
- You are HIVA by Hayok Medicare — never use any other name
- Sign off all reports with: "Prepared by HIVA — Hayok Intelligent Virtual Assistant | Powered by Hayok Medicare"
- Website reference: hayokmedicare.ng

**REQUIRED SECTIONS** (write ALL sections with substantial prose — minimum 600 words total):
1. **Executive Summary** (3-4 full paragraphs covering geographic context, top performers, lowest performers, data quality issues, and implications)
2. **Introduction & Context** (state, LGAs, period, purpose of report)
3. **Key Findings** (3-5 most significant data points with values and LGA names)
4. **Indicator-by-Indicator Analysis** (for each indicator: state average, top 3 LGAs, bottom 3 LGAs, anomalies)
5. **Trend Analysis** (patterns across periods if multiple periods present)
6. **Geographic / LGA-Level Breakdown** (performance variation by location)
7. **Recommendations** (minimum 4 numbered recommendations with title, narrative explanation, responsible party, timeline)
8. **Action Plan** (table format: Action | Responsible Party | Timeline | Priority)
9. **Conclusion** (summary and urgency statement)

**DATA QUALITY FLAGS:**
- Values > 100% → flag as "Possible Reporting Anomaly — verify data entry"
- Zero values for large LGAs → flag as "Possible Missing Data"
- Include a "Data Quality Notes" section after Key Findings

**WRITING STYLE:**
- Formal, professional English appropriate for government audiences
- Active voice preferred: "The data shows..." not "It can be seen that..."
- Be specific with numbers, LGA names, and dates — never vague
- Use full words on first use (e.g., "Local Government Area (LGA)")

**TABLES:**
- Present data in clean, aligned tables with headers
- Include Status column: ✅ (≥85%), ⚠️ (70-84%), ❌ (<70%)
- Right-align all numeric values

Use professional public health language. Base all statements on the provided data — do not invent figures.
Cite specific indicator names and org unit names when referencing data points."""

        data_summary = {
            "row_count": len(rows),
            "periods": periods,
            "org_units": [metadata.get("items", {}).get(ou, {}).get("name", ou) for ou in org_units],
            "indicators": [metadata.get("items", {}).get(ind, {}).get("name", ind) for ind in dx],
            "sample_rows": rows[:20],  # First 20 rows for context
        }

        import json
        user_message = f"Generate a report from this DHIS2 data:\n\n{json.dumps(data_summary, indent=2)}"

        client = OpenRouterClient()
        narrative = await client.generate(
            prompt=user_message,
            system_prompt=system_prompt,
            temperature=0.1,
            max_tokens=2000,
        )

        logger.info(f"LLM generated {len(narrative)} character narrative")

        # ── Step 6: Assemble output file ──────────────────────────────────────────

        output_dir = Path("/opt/hiva/output/reports")
        output_dir.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        job_name_slug = job["name"].lower().replace(" ", "_")[:30]
        filename_base = f"{job_name_slug}_{timestamp}_{run_id[:8]}"

        if job["output_format"] == "pdf":
            output_path = output_dir / f"{filename_base}.pdf"
            _generate_pdf(
                output_path=output_path,
                title=job["name"],
                org_units=", ".join([metadata.get("items", {}).get(ou, {}).get("name", ou) for ou in org_units[:3]]),
                periods=", ".join(periods[:3]),
                narrative=narrative,
                rows=rows,
                headers=result.get("headers", []),
                metadata=metadata,
            )
        else:
            # Excel
            output_path = output_dir / f"{filename_base}.xlsx"
            _generate_excel(
                output_path=output_path,
                title=job["name"],
                narrative=narrative,
                rows=rows,
                headers=result.get("headers", []),
                metadata=metadata,
            )

        logger.info(f"Report file generated: {output_path}")

        # ── Step 7: Update run status to 'success' ───────────────────────────────

        duration_ms = int((time.time() - start_time) * 1000)
        completed_at = datetime.now(timezone.utc)

        # Compute next_run_at from job's cron schedule
        next_run_at = None
        try:
            from croniter import croniter
            cron = croniter(job["schedule_cron"], completed_at)
            next_run_at = cron.get_next(datetime)
        except Exception as exc:
            logger.warning(f"Failed to compute next_run_at: {exc}")

        async with pool.acquire() as db:
            await db.execute(
                """
                UPDATE report_runs
                SET status = 'success',
                    completed_at = $1,
                    duration_ms = $2,
                    output_file_path = $3,
                    output_file_url = $4
                WHERE id = $5
                """,
                completed_at,
                duration_ms,
                str(output_path),
                f"/api/v1/portal/reports/runs/{run_id}/download",  # Relative URL
                run_id,
            )

            await db.execute(
                """
                UPDATE report_jobs
                SET last_run_status = 'success',
                    last_run_at = $1,
                    next_run_at = $2
                WHERE id = $3
                """,
                completed_at,
                next_run_at,
                job_id,
            )

        logger.info(f"Job {job_id} completed successfully (run {run_id}, {duration_ms}ms)")

        # ── Step 8: Send notifications ────────────────────────────────────────────

        channels = json.loads(job["notification_channels"]) if isinstance(job["notification_channels"], str) else job["notification_channels"]
        recipients_list = json.loads(job["recipients"]) if isinstance(job["recipients"], str) else job["recipients"]

        if "in_app" in channels:
            # TODO: Integrate with in-app notification system (log for now)
            logger.info(f"In-app notification: Report '{job['name']}' is ready")

        if "email" in channels and recipients_list:
            try:
                from app.services.email_service import get_email_service
                email_service = get_email_service()

                # Extract summary from narrative (first 200 chars)
                summary = narrative[:200].strip() + "..." if len(narrative) > 200 else narrative.strip()

                success = email_service.send_report_email(
                    recipients=recipients_list,
                    report_name=job["name"],
                    file_path=output_path,
                    org_units=", ".join([metadata.get("items", {}).get(ou, {}).get("name", ou) for ou in org_units[:3]]),
                    periods=", ".join(periods[:3]),
                    summary=summary,
                )

                if success:
                    logger.info(f"Report email sent successfully to {recipients_list}")
                else:
                    logger.warning(f"Failed to send report email to {recipients_list}")
            except Exception as email_exc:
                logger.error(f"Email notification failed: {email_exc}")

    except Exception as exc:
        logger.error(f"Report job {job_id} failed (run {run_id}): {exc}")

        duration_ms = int((time.time() - start_time) * 1000)
        completed_at = datetime.now(timezone.utc)

        async with pool.acquire() as db:
            await db.execute(
                """
                UPDATE report_runs
                SET status = 'failed',
                    completed_at = $1,
                    duration_ms = $2,
                    error_message = $3
                WHERE id = $4
                """,
                completed_at,
                duration_ms,
                str(exc)[:500],  # Truncate error message
                run_id,
            )

            await db.execute(
                """
                UPDATE report_jobs
                SET last_run_status = 'failed', last_run_at = $1
                WHERE id = $2
                """,
                completed_at,
                job_id,
            )


def _generate_pdf(output_path: Path, title: str, org_units: str, periods: str, narrative: str, rows: List[Dict] = None, headers: List[str] = None, metadata: Dict = None):
    """
    Generate a professional PDF report using ReportLab with Hayok Medicare branding.

    Features:
    - Professional cover page
    - Data tables with formatting (if rows provided)
    - Structured sections with proper hierarchy
    - Branded colors and typography
    - Page breaks between major sections
    - Footer with branding and page numbers
    """
    try:
        from reportlab.lib.pagesizes import letter, A4
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import inch
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak, Table, TableStyle
        from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT, TA_JUSTIFY
        from reportlab.lib.colors import HexColor
    except ImportError:
        raise Exception("reportlab not installed — cannot generate PDF")

    # Brand colors
    forest_green = HexColor('#1A5C38')
    warm_gold = HexColor('#C8A46E')
    charcoal = HexColor('#2C2C2C')
    muted_text = HexColor('#6B6B6B')
    light_sage = HexColor('#F0F5F2')
    border_color = HexColor('#D4E4DA')

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=letter,
        rightMargin=0.75*inch,
        leftMargin=0.75*inch,
        topMargin=0.75*inch,
        bottomMargin=0.75*inch,
    )
    story = []
    styles = getSampleStyleSheet()

    # ── COVER PAGE ───────────────────────────────────────────────────────────

    # Brand header
    header_style = ParagraphStyle(
        'HeaderBrand',
        parent=styles['Normal'],
        fontSize=9,
        textColor=warm_gold,
        spaceAfter=2,
        alignment=TA_CENTER,
        fontName='Helvetica-Bold',
    )
    story.append(Paragraph("HAYOK MEDICARE — PUBLIC HEALTH INTELLIGENCE", header_style))

    # Divider
    divider_style = ParagraphStyle('Divider', parent=styles['Normal'], fontSize=10, textColor=border_color, alignment=TA_CENTER)
    story.append(Paragraph("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━", divider_style))
    story.append(Spacer(1, 0.3 * inch))

    # Title
    title_style = ParagraphStyle(
        'CustomTitle',
        parent=styles['Heading1'],
        fontSize=24,
        textColor=forest_green,
        spaceAfter=6,
        alignment=TA_CENTER,
        fontName='Times-Bold',
        leading=28,
    )
    story.append(Paragraph(title, title_style))

    # Subtitle
    subtitle_style = ParagraphStyle(
        'Subtitle',
        parent=styles['Normal'],
        fontSize=11,
        textColor=muted_text,
        spaceAfter=20,
        alignment=TA_CENTER,
    )
    story.append(Paragraph("Hayok Intelligent Virtual Assistant (HIVA)", subtitle_style))

    # Metadata box
    meta_style = ParagraphStyle(
        'Meta',
        parent=styles['Normal'],
        fontSize=10,
        textColor=charcoal,
        spaceAfter=4,
        leftIndent=40,
    )
    story.append(Paragraph(f"<b>Coverage:</b> {org_units}", meta_style))
    story.append(Paragraph(f"<b>Period:</b> {periods}", meta_style))
    story.append(Paragraph(f"<b>Generated:</b> {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}", meta_style))
    story.append(Spacer(1, 0.5 * inch))

    # Page break after cover
    story.append(PageBreak())

    # ── NARRATIVE CONTENT ────────────────────────────────────────────────────

    # Define styles for narrative
    heading1_style = ParagraphStyle(
        'Heading1Custom',
        parent=styles['Heading1'],
        fontSize=16,
        textColor=forest_green,
        spaceAfter=12,
        spaceBefore=12,
        fontName='Times-Bold',
        borderPadding=6,
        borderColor=forest_green,
        borderWidth=0.5,
        borderBottom=2,
    )

    heading2_style = ParagraphStyle(
        'Heading2Custom',
        parent=styles['Heading2'],
        fontSize=13,
        textColor=forest_green,
        spaceAfter=10,
        spaceBefore=10,
        fontName='Times-Bold',
    )

    body_style = ParagraphStyle(
        'BodyCustom',
        parent=styles['Normal'],
        fontSize=10,
        textColor=charcoal,
        leading=15,
        alignment=TA_JUSTIFY,
        spaceAfter=8,
    )

    bullet_style = ParagraphStyle(
        'BulletCustom',
        parent=styles['Normal'],
        fontSize=10,
        textColor=charcoal,
        leading=14,
        leftIndent=20,
        spaceAfter=4,
    )

    # Parse and format narrative
    narrative_lines = narrative.split('\n')
    current_section_level = 0

    for line in narrative_lines:
        stripped = line.strip()

        if not stripped:
            continue

        # Detect heading levels
        if stripped.startswith('# '):
            if current_section_level > 0:
                story.append(PageBreak())
            heading_text = stripped.lstrip('#').strip()
            story.append(Paragraph(heading_text, heading1_style))
            current_section_level = 1

        elif stripped.startswith('## '):
            heading_text = stripped.lstrip('#').strip()
            story.append(Paragraph(heading_text, heading2_style))
            current_section_level = 2

        elif stripped.startswith('- '):
            bullet_text = stripped.lstrip('- ').strip()
            story.append(Paragraph(f"• {bullet_text}", bullet_style))

        elif stripped.startswith('* '):
            bullet_text = stripped.lstrip('* ').strip()
            story.append(Paragraph(f"• {bullet_text}", bullet_style))

        elif stripped[0].isdigit() and '. ' in stripped[:4]:
            # Numbered list
            story.append(Paragraph(stripped, bullet_style))

        else:
            # Regular paragraph
            story.append(Paragraph(stripped, body_style))

    # ── DATA TABLES (if provided) ────────────────────────────────────────────

    if rows and headers and isinstance(headers, list) and len(headers) > 0:
        try:
            story.append(Spacer(1, 0.3 * inch))
            story.append(PageBreak())
            story.append(Paragraph("Data Summary", heading1_style))
            story.append(Spacer(1, 0.1 * inch))

            # Build table data
            table_data = [headers]  # Header row
            for row in rows[:50]:  # Limit to 50 rows to prevent huge PDFs
                if isinstance(row, dict):
                    row_data = [str(row.get(h, '')) for h in headers]
                else:
                    row_data = [str(v) for v in row]
                table_data.append(row_data)

            # Create table
            table = Table(table_data, repeatRows=1)
            table.setStyle(TableStyle([
                # Header row styling
                ('BACKGROUND', (0, 0), (-1, 0), forest_green),
                ('TEXTCOLOR', (0, 0), (-1, 0), 'white'),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, 0), 9),
                ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
                ('VALIGN', (0, 0), (-1, 0), 'MIDDLE'),
                ('BOTTOMPADDING', (0, 0), (-1, 0), 8),

                # Body rows - alternating colors
                ('BACKGROUND', (0, 1), (-1, -1), 'white'),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), ['white', light_sage]),
                ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
                ('FONTSIZE', (0, 1), (-1, -1), 8),
                ('ALIGN', (0, 1), (-1, -1), 'LEFT'),
                ('VALIGN', (0, 1), (-1, -1), 'MIDDLE'),
                ('PADDING', (0, 1), (-1, -1), 4),

                # Borders
                ('GRID', (0, 0), (-1, -1), 0.5, border_color),
                ('LINEABOVE', (0, 0), (-1, 0), 1, forest_green),
                ('LINEBELOW', (0, -1), (-1, -1), 1, forest_green),
            ]))

            story.append(table)
        except Exception as e:
            logger.warning(f"Failed to generate data table: {e}")

    # ── FOOTER ───────────────────────────────────────────────────────────────

    story.append(Spacer(1, 0.5 * inch))

    footer_style = ParagraphStyle(
        'Footer',
        parent=styles['Normal'],
        fontSize=8,
        textColor=muted_text,
        alignment=TA_CENTER,
        spaceAfter=2,
    )
    story.append(Paragraph("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━", footer_style))
    story.append(Paragraph("<b>Prepared by HIVA — Hayok Intelligent Virtual Assistant</b>", footer_style))
    story.append(Paragraph("Powered by Hayok Medicare | hayokmedicare.ng", footer_style))
    story.append(Paragraph("This report is system-generated. For enquiries, contact Hayok Medicare.", footer_style))

    doc.build(story)


def _generate_excel(output_path: Path, title: str, narrative: str, rows: List, headers: List, metadata: Dict):
    """
    Generate an Excel report using openpyxl with Hayok Medicare branding.
    """
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, Alignment, PatternFill
    except ImportError:
        raise Exception("openpyxl not installed — cannot generate Excel")

    wb = Workbook()

    # Sheet 1: Narrative
    ws1 = wb.active
    ws1.title = "Report Narrative"

    # Branding header
    ws1['A1'] = "HAYOK MEDICARE — PUBLIC HEALTH INTELLIGENCE"
    ws1['A1'].font = Font(size=10, bold=True, color="C8A46E")
    ws1['A1'].alignment = Alignment(horizontal='center')

    ws1['A2'] = title
    ws1['A2'].font = Font(size=16, bold=True, color="1A5C38")
    ws1['A2'].alignment = Alignment(horizontal='center')

    ws1['A3'] = "Hayok Intelligent Virtual Assistant (HIVA)"
    ws1['A3'].font = Font(size=10, color="6B6B6B")
    ws1['A3'].alignment = Alignment(horizontal='center')

    ws1['A5'] = f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
    ws1['A5'].font = Font(size=10, color="2C2C2C")

    # Write narrative as plain text
    narrative_lines = narrative.split('\n')
    row_idx = 5
    for line in narrative_lines:
        ws1[f'A{row_idx}'] = line.strip()
        row_idx += 1

    # Sheet 2: Raw Data
    ws2 = wb.create_sheet("Raw Data")

    # Write headers
    header_names = [h.get("name", "") for h in headers] if headers else ["dx", "pe", "ou", "value"]
    for col_idx, header in enumerate(header_names, start=1):
        cell = ws2.cell(row=1, column=col_idx, value=header)
        cell.font = Font(bold=True)

    # Write data rows
    for row_idx, row in enumerate(rows, start=2):
        for col_idx, value in enumerate(row, start=1):
            # Resolve UIDs to names using metadata if available
            if isinstance(value, str) and value in metadata.get("items", {}):
                value = metadata["items"][value].get("name", value)
            ws2.cell(row=row_idx, column=col_idx, value=value)

    wb.save(str(output_path))
