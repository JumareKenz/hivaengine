"""
`research.list_documents` (app/fabric/document_inventory.py) — real Postgres tenant resolution
(mirrors test_compliance_capabilities.py's own convention: a real bridge row via
TenantRepository.get_or_create_by_chatbot_platform_org_id), with a FAKE DocumentsConnector — the
connector's own real behavior (chatbot_platform HTTP calls, credential resolution, error shapes)
is already covered by test_documents_connector.py; this file only proves the capability's own
job: tenant-id translation and CapabilityResult shaping.
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import uuid
from datetime import datetime, timezone

import pytest

from app.core.database import async_session
from app.fabric.document_inventory import ListDocumentsCapability
from app.repositories.tenant_repo import TenantRepository
from app.tools.internal.chatbot_platform_client import DocumentSummary
from shared.fabric.contracts import CapabilityContext, CapabilityRequest, PermissionDenied


def _ctx(org_id: str) -> CapabilityContext:
    return CapabilityContext(tenant_id=org_id, user_id="user-1", roles=["org_admin"], correlation_id="corr-1")


class _FakeDocumentsConnector:
    connector_type = "documents"

    def __init__(self, documents: list[DocumentSummary] | None = None, error: Exception | None = None) -> None:
        self._documents = documents or []
        self._error = error

    async def list_documents(self, ctx):
        if self._error:
            raise self._error
        return self._documents


def _doc(name: str, status: str = "ready") -> DocumentSummary:
    return DocumentSummary(
        id=uuid.uuid4(),
        filename=name,
        content_type="application/pdf",
        file_size=100,
        status=status,
        error_message=None,
        chunk_count=5,
        page_count=2,
        created_at=datetime.now(timezone.utc),
    )


@pytest.fixture
def org_id():
    return f"org-{uuid.uuid4()}"


async def _register_tenant(org_id: str) -> None:
    async with async_session() as session:
        await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(org_id)
        await session.commit()


async def test_returns_real_shaped_document_list(org_id):
    await _register_tenant(org_id)
    connector = _FakeDocumentsConnector(documents=[_doc("a.pdf"), _doc("b.pdf", status="failed")])
    capability = ListDocumentsCapability(connector)

    result = await capability.execute(CapabilityRequest(payload={}), _ctx(org_id))

    assert result.success is True
    assert result.output["count"] == 2
    assert result.output["documents"][0]["filename"] == "a.pdf"
    assert result.output["documents"][1]["status"] == "failed"


async def test_unregistered_tenant_raises_permission_denied():
    connector = _FakeDocumentsConnector(documents=[_doc("a.pdf")])
    capability = ListDocumentsCapability(connector)

    with pytest.raises(PermissionDenied):
        await capability.execute(CapabilityRequest(payload={}), _ctx(f"unregistered-{uuid.uuid4()}"))


async def test_connector_failure_degrades_to_unsuccessful_result_not_a_crash(org_id):
    await _register_tenant(org_id)
    connector = _FakeDocumentsConnector(error=RuntimeError("no API key configured"))
    capability = ListDocumentsCapability(connector)

    result = await capability.execute(CapabilityRequest(payload={}), _ctx(org_id))

    assert result.success is False
    assert "API key" in result.error.message


def test_descriptor_is_registered_correctly():
    from shared.fabric.contracts import CapabilityDomain, Stability

    capability = ListDocumentsCapability(_FakeDocumentsConnector())
    assert capability.descriptor.name == "research.list_documents"
    assert capability.descriptor.domain == CapabilityDomain.KNOWLEDGE_INTELLIGENCE
    assert capability.descriptor.stability == Stability.EXPERIMENTAL
    assert capability.descriptor.permissions.mutating is False
    assert capability.descriptor.permissions.requires_approval is False
