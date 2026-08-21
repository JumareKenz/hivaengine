"""
Data export endpoints: PDF, PPTX, and DOCX. Used by DHIS2 Intelligence's
report/chart generation, among other portal features — this module itself
is generic and not DHIS2-specific.

POST /api/v1/portal/export/pdf   - render table data as a PDF report
POST /api/v1/portal/export/pptx  - render table data as a PowerPoint deck
POST /api/v1/portal/export/docx  - render table data as a Word document

Auth: X-API-Key (org_member — viewers can export).

The caller provides pre-fetched data (list of dicts) plus column names and a
title.  No DB query is executed here; the caller is responsible for fetching
the rows first.
"""
from __future__ import annotations

import io
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.v1.agency.auth import OrgUser, require_org_member_any_scope

# Genuinely shared across products (both HivaLink- and DHIS2-scoped callers export reports) —
# require_org_member_any_scope accepts either, rather than locking this to one surface. PDF/DOCX
# are full written reports (Enterprise Intelligence's generate_professional_report); PPTX is
# closer to a visual dashboard deck (generate_dashboard).
_require_report_export = require_org_member_any_scope(
    ["hivalink", "dhis2"], hiu_category="enterprise_intelligence", hiu_action="generate_professional_report",
)
_require_dashboard_export = require_org_member_any_scope(
    ["hivalink", "dhis2"], hiu_category="enterprise_intelligence", hiu_action="generate_dashboard",
)

logger = logging.getLogger("hiva.portal.export")

router = APIRouter()


# ── Request model ─────────────────────────────────────────────────────────────

class ExportRequest(BaseModel):
    title: str = Field("HIVA Report", max_length=255)
    subtitle: Optional[str] = Field(None, max_length=512)
    columns: List[str] = Field(..., min_length=1, description="Ordered column names to include")
    data: List[Dict[str, Any]] = Field(..., description="Rows as list of dicts")


# ── PDF ───────────────────────────────────────────────────────────────────────

@router.post(
    "/export/pdf",
    summary="Export tabular data as a PDF report",
    response_class=StreamingResponse,
)
async def export_pdf(
    body: ExportRequest,
    user: OrgUser = Depends(_require_report_export),
) -> StreamingResponse:
    pdf_bytes = _build_pdf(body)
    filename = _safe_filename(body.title) + ".pdf"
    return StreamingResponse(
        io.BytesIO(pdf_bytes),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _build_pdf(body: ExportRequest) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import (
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), rightMargin=1.5*cm, leftMargin=1.5*cm,
                             topMargin=2*cm, bottomMargin=2*cm)
    styles = getSampleStyleSheet()
    elements = []

    # Title
    elements.append(Paragraph(body.title, styles["Title"]))
    if body.subtitle:
        elements.append(Paragraph(body.subtitle, styles["Normal"]))
    elements.append(Spacer(1, 0.5*cm))

    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    elements.append(Paragraph(f"Generated: {generated_at}", styles["Normal"]))
    elements.append(Spacer(1, 0.5*cm))

    # Table
    header = body.columns
    rows = [[str(row.get(col, "")) for col in header] for row in body.data]
    table_data = [header] + rows

    col_count = len(header)
    available_width = landscape(A4)[0] - 3*cm
    col_width = available_width / col_count

    table = Table(table_data, colWidths=[col_width] * col_count, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0E4D92")),
        ("TEXTCOLOR",  (0, 0), (-1, 0), colors.white),
        ("FONTNAME",   (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE",   (0, 0), (-1, 0), 9),
        ("ALIGN",      (0, 0), (-1, -1), "LEFT"),
        ("FONTNAME",   (0, 1), (-1, -1), "Helvetica"),
        ("FONTSIZE",   (0, 1), (-1, -1), 8),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#EEF3FA")]),
        ("GRID",       (0, 0), (-1, -1), 0.4, colors.HexColor("#BBBBBB")),
        ("TOPPADDING",    (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING",   (0, 0), (-1, -1), 5),
    ]))
    elements.append(table)

    doc.build(elements)
    return buf.getvalue()


# ── PPTX ──────────────────────────────────────────────────────────────────────

@router.post(
    "/export/pptx",
    summary="Export tabular data as a PowerPoint presentation",
    response_class=StreamingResponse,
)
async def export_pptx(
    body: ExportRequest,
    user: OrgUser = Depends(_require_dashboard_export),
) -> StreamingResponse:
    pptx_bytes = _build_pptx(body)
    filename = _safe_filename(body.title) + ".pptx"
    return StreamingResponse(
        io.BytesIO(pptx_bytes),
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _build_pptx(body: ExportRequest) -> bytes:
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.util import Inches, Pt

    prs = Presentation()
    prs.slide_width = Inches(13.33)
    prs.slide_height = Inches(7.5)

    _add_title_slide(prs, body.title, body.subtitle)

    # Split data into pages of 20 rows each
    page_size = 20
    chunks = [body.data[i:i + page_size] for i in range(0, max(len(body.data), 1), page_size)]

    for page_num, chunk in enumerate(chunks, start=1):
        slide_title = body.title if len(chunks) == 1 else f"{body.title} ({page_num}/{len(chunks)})"
        _add_data_slide(prs, slide_title, body.columns, chunk)

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _add_title_slide(prs, title: str, subtitle: Optional[str]) -> None:
    from pptx.dml.color import RGBColor
    from pptx.util import Inches, Pt

    layout = prs.slide_layouts[0]  # Title Slide
    slide = prs.slides.add_slide(layout)

    slide.shapes.title.text = title
    if subtitle:
        slide.placeholders[1].text = subtitle

    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    txBox = slide.shapes.add_textbox(Inches(0.5), Inches(6.8), Inches(12), Inches(0.4))
    tf = txBox.text_frame
    tf.text = f"Generated: {generated_at}"
    tf.paragraphs[0].runs[0].font.size = Pt(10)
    tf.paragraphs[0].runs[0].font.color.rgb = RGBColor(0x88, 0x88, 0x88)


def _add_data_slide(prs, title: str, columns: List[str], rows: List[Dict[str, Any]]) -> None:
    from pptx.dml.color import RGBColor
    from pptx.util import Inches, Pt

    layout = prs.slide_layouts[5]  # Blank
    slide = prs.slides.add_slide(layout)

    # Title text box
    txBox = slide.shapes.add_textbox(Inches(0.4), Inches(0.2), Inches(12.5), Inches(0.6))
    tf = txBox.text_frame
    tf.text = title
    run = tf.paragraphs[0].runs[0]
    run.font.size = Pt(20)
    run.font.bold = True
    run.font.color.rgb = RGBColor(0x0E, 0x4D, 0x92)

    if not columns:
        return

    col_count = len(columns)
    row_count = len(rows) + 1  # +1 for header

    # Table dimensions
    left = Inches(0.4)
    top = Inches(1.0)
    width = Inches(12.5)
    height = Inches(0.4 * row_count)

    table = slide.shapes.add_table(row_count, col_count, left, top, width, height).table

    col_width = int(width / col_count)
    for i in range(col_count):
        table.columns[i].width = col_width

    # Header row
    for ci, col_name in enumerate(columns):
        cell = table.cell(0, ci)
        cell.text = col_name
        cell.fill.solid()
        cell.fill.fore_color.rgb = RGBColor(0x0E, 0x4D, 0x92)
        para = cell.text_frame.paragraphs[0]
        run = para.runs[0] if para.runs else para.add_run()
        run.text = col_name
        run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        run.font.bold = True
        run.font.size = Pt(9)

    # Data rows
    for ri, row in enumerate(rows, start=1):
        bg = RGBColor(0xFF, 0xFF, 0xFF) if ri % 2 == 1 else RGBColor(0xEE, 0xF3, 0xFA)
        for ci, col_name in enumerate(columns):
            cell = table.cell(ri, ci)
            val = str(row.get(col_name, ""))
            cell.text = val
            cell.fill.solid()
            cell.fill.fore_color.rgb = bg
            para = cell.text_frame.paragraphs[0]
            run = para.runs[0] if para.runs else para.add_run()
            run.text = val
            run.font.size = Pt(8)


# ── DOCX ──────────────────────────────────────────────────────────────────────

@router.post(
    "/export/docx",
    summary="Export tabular data as a Word document",
    response_class=StreamingResponse,
)
async def export_docx(
    body: ExportRequest,
    user: OrgUser = Depends(_require_report_export),
) -> StreamingResponse:
    docx_bytes = _build_docx(body)
    filename = _safe_filename(body.title) + ".docx"
    return StreamingResponse(
        io.BytesIO(docx_bytes),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _build_docx(body: ExportRequest) -> bytes:
    from docx import Document
    from docx.shared import Pt, RGBColor

    doc = Document()

    doc.add_heading(body.title, level=0)
    if body.subtitle:
        doc.add_paragraph(body.subtitle)

    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    meta_para = doc.add_paragraph(f"Generated: {generated_at}")
    meta_run = meta_para.runs[0]
    meta_run.font.size = Pt(9)
    meta_run.font.color.rgb = RGBColor(0x88, 0x88, 0x88)

    if body.columns:
        table = doc.add_table(rows=1, cols=len(body.columns))
        table.style = "Light Grid Accent 1"
        header_cells = table.rows[0].cells
        for i, col_name in enumerate(body.columns):
            header_cells[i].text = col_name
            for paragraph in header_cells[i].paragraphs:
                for run in paragraph.runs:
                    run.font.bold = True

        for row in body.data:
            row_cells = table.add_row().cells
            for i, col_name in enumerate(body.columns):
                row_cells[i].text = str(row.get(col_name, ""))

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ── Utility ───────────────────────────────────────────────────────────────────

def _safe_filename(title: str) -> str:
    import re
    safe = re.sub(r"[^\w\s-]", "", title).strip()
    safe = re.sub(r"[\s-]+", "_", safe)
    return safe[:80] or "hiva_report"
