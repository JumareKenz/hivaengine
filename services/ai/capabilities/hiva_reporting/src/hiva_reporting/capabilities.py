"""
reporting.render — Phase 2D's directly-invokable capability (PHASE2.md §7).

Renders one structured tabular payload as PDF, PPTX, DOCX, or CSV. PDF/PPTX/DOCX delegate to
admin_chat's real renderers over HTTP (reportlab / python-pptx / python-docx — nothing
duplicated); CSV is deterministic stdlib serialization owned by this package, since no upstream
CSV renderer exists anywhere (see csv_renderer.py's docstring).

Deliberately does NOT cover delivery (email) or scheduling: delivery is mutating and
approval-gated by design, reachable only through the conversational governance gate (ADR-005) —
never through the direct capability-invoke surface this class implements. Scheduling is a
materially larger surface (job lifecycle, polling, download) scoped to a later increment.
"""

import base64
import time
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityDescriptor,
    CapabilityDomain,
    CapabilityHealth,
    CapabilityPermissions,
    CapabilityRequest,
    CapabilityResult,
    CapabilityUnavailable,
    HealthStatus,
    InvalidCapabilityInput,
    PermissionDenied,
    Stability,
)

from hiva_reporting.csv_renderer import render_csv
from hiva_reporting.upstream import ExportUpstream, UpstreamStatusError, UpstreamUnreachable

OWNER = "hiva-reporting"
MARKETPLACE_DOMAIN = CapabilityDomain.REPORTING_ANALYTICS
DOCUMENTATION = "docs/platform/PHASE2.md §7 (Phase 2D — Reporting & Analytics)"
HEALTHCARE_DOMAINS: list[str] = []
"""Format-agnostic document rendering — not specific to any healthcare business function on its
own (the tabular payload it renders could be a claims report or anything else)."""

CONTENT_TYPES = {
    "pdf": "application/pdf",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "csv": "text/csv",
}


class RenderInput(BaseModel):
    title: str = Field(default="HIVA Report", max_length=255)
    subtitle: str | None = Field(default=None, max_length=512)
    columns: list[str] = Field(min_length=1, description="Ordered column names to include.")
    data: list[dict[str, Any]] = Field(description="Rows as a list of dicts.")
    format: str = Field(description="One of: pdf, pptx, docx, csv.")


class RenderOutput(BaseModel):
    format: str
    content_type: str
    filename: str
    size_bytes: int
    content_base64: str = Field(
        description="Base64-encoded rendered document. The fabric's CapabilityResult.output is "
        "JSON; this is the honest way to carry binary content through it — there is no separate "
        "binary-attachment channel today."
    )


class ReportingRenderCapability:
    descriptor: ClassVar[CapabilityDescriptor] = CapabilityDescriptor(
        name="reporting.render",
        version="0.1.0",
        title="Render structured data as a document",
        description=(
            "Render a title/subtitle/columns/rows payload as a PDF, PPTX, or CSV document. "
            "PDF and PPTX are produced by admin_chat's existing renderers; CSV is deterministic "
            "local serialization. Read-only — does not deliver or store the result."
        ),
        category="reporting",
        stability=Stability.EXPERIMENTAL,
        permissions=CapabilityPermissions(
            # Matches export.py's own gate exactly (require_org_member: org_viewer and up) —
            # rendering is read-only over caller-supplied data, so this is not more restrictive
            # than what the upstream route itself already enforces.
            required_roles=["org_viewer"],
            mutating=False,
            requires_approval=False,
            timeout_seconds=30.0,
        ),
        tags=["reporting", "export", "pdf", "pptx", "csv"],
        owner=OWNER,
        domain=MARKETPLACE_DOMAIN,
        supported_healthcare_domains=HEALTHCARE_DOMAINS,
        documentation=DOCUMENTATION,
        input_model=RenderInput,
        output_model=RenderOutput,
    )

    def __init__(self, upstream: ExportUpstream) -> None:
        self._upstream = upstream

    async def execute(self, request: CapabilityRequest, ctx: CapabilityContext) -> CapabilityResult:
        parsed = RenderInput.model_validate(request.payload)
        fmt = parsed.format.lower()
        if fmt not in CONTENT_TYPES:
            raise InvalidCapabilityInput(
                f"Unsupported format {parsed.format!r}. Supported: {sorted(CONTENT_TYPES)}."
            )

        started = time.monotonic()

        if fmt == "csv":
            content = render_csv(parsed.columns, parsed.data)
        else:
            if not ctx.bearer_token:
                raise PermissionDenied(
                    "Rendering to pdf/pptx/docx requires the caller's own bearer token to be "
                    "forwarded (admin_chat authorizes the export route per-caller, not "
                    "per-tenant); csv rendering needs no upstream call and works without one."
                )
            try:
                if fmt == "pdf":
                    content = await self._upstream.export_pdf(
                        bearer_token=ctx.bearer_token,
                        title=parsed.title,
                        subtitle=parsed.subtitle,
                        columns=parsed.columns,
                        data=parsed.data,
                    )
                elif fmt == "pptx":
                    content = await self._upstream.export_pptx(
                        bearer_token=ctx.bearer_token,
                        title=parsed.title,
                        subtitle=parsed.subtitle,
                        columns=parsed.columns,
                        data=parsed.data,
                    )
                else:
                    content = await self._upstream.export_docx(
                        bearer_token=ctx.bearer_token,
                        title=parsed.title,
                        subtitle=parsed.subtitle,
                        columns=parsed.columns,
                        data=parsed.data,
                    )
            except UpstreamStatusError as exc:
                raise _translate(exc) from exc
            except UpstreamUnreachable as exc:
                raise CapabilityUnavailable(
                    f"admin_chat could not be reached to render the report: {exc}",
                    upstream="admin_chat",
                ) from exc

        output = RenderOutput(
            format=fmt,
            content_type=CONTENT_TYPES[fmt],
            filename=f"{_safe_filename(parsed.title)}.{fmt}",
            size_bytes=len(content),
            content_base64=base64.b64encode(content).decode("ascii"),
        )
        return CapabilityResult(
            success=True,
            capability=self.descriptor.name,
            version=self.descriptor.version,
            output=output.model_dump(),
            execution_ms=int((time.monotonic() - started) * 1000),
            correlation_id=ctx.correlation_id,
        )

    async def health(self) -> CapabilityHealth:
        ok, detail = await self._upstream.probe_health()
        return CapabilityHealth(
            status=HealthStatus.HEALTHY if ok else HealthStatus.UNHEALTHY,
            detail=detail + " (csv rendering has no upstream dependency and is unaffected "
            "by this check)",
            upstream={"admin_chat": "healthy" if ok else "unreachable"},
        )


def _translate(exc: UpstreamStatusError) -> Exception:
    status = exc.status_code
    if status in (401, 403):
        return PermissionDenied(
            "admin_chat rejected the caller's token for the export route.",
        )
    if status == 422:
        return InvalidCapabilityInput(f"The render request was rejected: {exc.body_preview}")
    return CapabilityUnavailable(
        f"admin_chat returned an unexpected status {status} for the export request.",
        upstream="admin_chat",
    )


def _safe_filename(title: str) -> str:
    import re

    safe = re.sub(r"[^\w\s-]", "", title).strip()
    safe = re.sub(r"[\s-]+", "_", safe)
    return safe[:80] or "hiva_report"


def build_capabilities(*, admin_chat_base_url: str) -> list[ReportingRenderCapability]:
    return [ReportingRenderCapability(ExportUpstream(admin_chat_base_url))]
