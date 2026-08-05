import base64

import pytest

from shared.fabric.contracts import (
    Capability,
    CapabilityContext,
    CapabilityRequest,
    CapabilityUnavailable,
    InvalidCapabilityInput,
    PermissionDenied,
)
from shared.fabric.registry import CapabilityRegistry

from hiva_reporting import build_capabilities
from hiva_reporting.capabilities import ReportingRenderCapability

# Bare import, not `from tests.fixtures import ...`: this suite's own conftest.py must put
# services/ai on sys.path (for `shared.*` above) — and services/ai has its own real, unrelated
# tests/ directory with no __init__.py, so `tests` as a package name resolves ambiguously/
# incorrectly once both are on sys.path. `hiva_reporting/tests` (this file's own directory) is
# already on sys.path via pytest's own import-mode=prepend rootpath insertion, so fixtures.py
# (right next to this file) is directly importable without going through the `tests.` prefix at
# all — sidesteps the collision instead of fighting sys.path ordering. Found and fixed while
# adding Phase 6 DOCX export tests; this suite apparently never actually ran successfully before.
from fixtures import FakeUpstream, status_error

CTX_WITH_TOKEN = CapabilityContext(
    tenant_id="tenant-1", roles=["org_viewer"], bearer_token="real.jwt.token"
)
CTX_NO_TOKEN = CapabilityContext(tenant_id="tenant-1", roles=["org_viewer"])


def request_for(fmt: str, **overrides) -> CapabilityRequest:
    payload = {
        "title": "My Report",
        "columns": ["a", "b"],
        "data": [{"a": 1, "b": 2}],
        "format": fmt,
    }
    payload.update(overrides)
    return CapabilityRequest(payload=payload)


async def test_csv_needs_no_bearer_token_and_no_upstream_call():
    upstream = FakeUpstream()
    cap = ReportingRenderCapability(upstream)
    result = await cap.execute(request_for("csv"), CTX_NO_TOKEN)
    assert result.success
    assert result.output["format"] == "csv"
    assert result.output["content_type"] == "text/csv"
    assert upstream.calls == []
    decoded = base64.b64decode(result.output["content_base64"]).decode()
    assert "a,b" in decoded


async def test_pdf_forwards_bearer_token_and_payload():
    upstream = FakeUpstream(content=b"%PDF-real-bytes")
    cap = ReportingRenderCapability(upstream)
    result = await cap.execute(request_for("pdf", subtitle="Q3"), CTX_WITH_TOKEN)
    assert result.success
    assert result.output["format"] == "pdf"
    assert result.output["content_type"] == "application/pdf"
    assert result.output["filename"] == "My_Report.pdf"
    assert base64.b64decode(result.output["content_base64"]) == b"%PDF-real-bytes"
    call = upstream.calls[0]
    assert call["kind"] == "pdf"
    assert call["bearer_token"] == "real.jwt.token"
    assert call["title"] == "My Report"
    assert call["subtitle"] == "Q3"
    assert call["columns"] == ["a", "b"]


async def test_pptx_forwards_bearer_token():
    upstream = FakeUpstream()
    cap = ReportingRenderCapability(upstream)
    result = await cap.execute(request_for("pptx"), CTX_WITH_TOKEN)
    assert result.output["content_type"].endswith("presentationml.presentation")
    assert upstream.calls[0]["kind"] == "pptx"


async def test_docx_forwards_bearer_token_and_payload():
    upstream = FakeUpstream(content=b"PK-fake-docx-bytes")
    cap = ReportingRenderCapability(upstream)
    result = await cap.execute(request_for("docx", subtitle="Q3"), CTX_WITH_TOKEN)
    assert result.success
    assert result.output["format"] == "docx"
    assert result.output["content_type"].endswith("wordprocessingml.document")
    assert result.output["filename"] == "My_Report.docx"
    assert base64.b64decode(result.output["content_base64"]) == b"PK-fake-docx-bytes"
    call = upstream.calls[0]
    assert call["kind"] == "docx"
    assert call["bearer_token"] == "real.jwt.token"
    assert call["subtitle"] == "Q3"


async def test_docx_without_bearer_token_is_permission_denied():
    cap = ReportingRenderCapability(FakeUpstream())
    with pytest.raises(PermissionDenied, match="bearer token"):
        await cap.execute(request_for("docx"), CTX_NO_TOKEN)


async def test_pdf_without_bearer_token_is_permission_denied():
    cap = ReportingRenderCapability(FakeUpstream())
    with pytest.raises(PermissionDenied, match="bearer token"):
        await cap.execute(request_for("pdf"), CTX_NO_TOKEN)


async def test_unsupported_format_is_invalid_input_before_any_call():
    upstream = FakeUpstream()
    cap = ReportingRenderCapability(upstream)
    with pytest.raises(InvalidCapabilityInput, match="Unsupported format"):
        await cap.execute(request_for("xml"), CTX_WITH_TOKEN)
    assert upstream.calls == []


@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, PermissionDenied), (403, PermissionDenied), (422, InvalidCapabilityInput), (500, CapabilityUnavailable)],
)
async def test_upstream_status_translation(status, expected):
    cap = ReportingRenderCapability(FakeUpstream(error=status_error(status)))
    with pytest.raises(expected):
        await cap.execute(request_for("pdf"), CTX_WITH_TOKEN)


def test_contract_registers_and_satisfies_protocol():
    registry = CapabilityRegistry()
    for capability in build_capabilities(admin_chat_base_url="http://127.0.0.1:8001"):
        assert isinstance(capability, Capability)
        registry.register(capability)
    assert registry.names() == ["reporting.render"]
    d = registry.describe("reporting.render", None)
    assert d.permissions.mutating is False
    assert d.permissions.required_roles == ["org_viewer"]
    assert d.dependencies == []
    dumped = d.model_dump(mode="json")
    assert "format" in dumped["input_schema"]["properties"]
    assert "content_base64" in dumped["output_schema"]["properties"]
