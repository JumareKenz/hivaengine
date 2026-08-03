"""
DocumentsConnector against a local fake server that mirrors chatbot_platform's real, verified
contract (GET /api/v1/chat/{slug}/config, POST /api/v1/chat/{slug} -> ChatResponse) — the mount
path and response shape were confirmed against the live chatbot_platform service and a real
active chatbot ('ohis-assistant') during development; this test pins that contract without
depending on a live service being up for CI.
"""

import asyncio
import threading

import pytest
import uvicorn
from fastapi import FastAPI

from app.tools.connectors.base import ConnectorContext
from app.tools.connectors.credential_resolver import ResolvedConnection
from app.tools.connectors.documents import DocumentsConnector


_REAL_ORG_API_KEY = "cp_test_key_abc123"  # a real, fixed value the fake server checks for


@pytest.fixture(scope="module")
def fake_chatbot_platform():
    app = FastAPI()

    @app.get("/api/v1/chat/{slug}/config")
    async def config(slug: str):
        if slug != "known-slug":
            from fastapi import HTTPException

            raise HTTPException(status_code=404, detail="not found")
        return {"name": "Test Bot", "slug": slug, "welcome_message": "hi", "brand_color": "#000"}

    @app.post("/api/v1/chat/{slug}")
    async def chat(slug: str, body: dict):
        if slug != "known-slug":
            from fastapi import HTTPException

            raise HTTPException(status_code=404, detail="Chatbot not found or not active")
        return {
            "conversation_id": "11111111-1111-1111-1111-111111111111",
            "message_id": "22222222-2222-2222-2222-222222222222",
            "answer": f"Answering '{body['message']}' for {slug}",
            "confidence_level": "HIGH",
            "confidence_score": 0.9,
            "is_grounded": True,
            "citations": [
                {
                    "document_id": "33333333-3333-3333-3333-333333333333",
                    "filename": "handbook.pdf",
                    "chunk_index": 2,
                    "content_preview": "...",
                    "score": 0.87,
                }
            ],
            "retrieval_time_ms": 12,
            "generation_time_ms": 340,
        }

    @app.get("/api/v1/chatbots")
    async def list_chatbots():
        return {
            "items": [{"id": "44444444-4444-4444-4444-444444444444", "slug": "known-slug"}],
            "total": 1, "page": 1, "page_size": 100, "pages": 1,
        }

    @app.get("/api/v1/chatbots/{chatbot_id}/documents")
    async def list_documents(chatbot_id: str):
        return {
            "items": [
                {
                    "id": "55555555-5555-5555-5555-555555555555",
                    "chatbot_id": chatbot_id,
                    "filename": "handbook.pdf",
                    "content_type": "application/pdf",
                    "file_size": 12345,
                    "file_hash": "deadbeef",
                    "status": "ready",
                    "error_message": None,
                    "chunk_count": 42,
                    "page_count": 10,
                    "processing_time_ms": 500,
                    "created_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-01-01T00:00:00Z",
                },
                {
                    "id": "66666666-6666-6666-6666-666666666666",
                    "chatbot_id": chatbot_id,
                    "filename": "broken.docx",
                    "content_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    "file_size": 999,
                    "file_hash": "cafebabe",
                    "status": "failed",
                    "error_message": "could not extract text",
                    "chunk_count": 0,
                    "page_count": None,
                    "processing_time_ms": None,
                    "created_at": "2026-01-02T00:00:00Z",
                    "updated_at": "2026-01-02T00:00:00Z",
                },
            ],
            "total": 2, "page": 1, "page_size": 100, "pages": 1,
        }

    config_ = uvicorn.Config(app, host="127.0.0.1", port=8972, log_level="warning")
    server = uvicorn.Server(config_)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    async def wait_ready():
        for _ in range(100):
            if server.started:
                return
            await asyncio.sleep(0.02)
        raise RuntimeError("fake chatbot_platform server did not start")

    asyncio.run(wait_ready())
    yield "http://127.0.0.1:8972"
    server.should_exit = True
    thread.join(timeout=5)


class _FakeCredentialResolver:
    def __init__(self, config: dict, secret: str | None = None) -> None:
        self._resolved = ResolvedConnection(config=config, secret=secret)
        self.last_connection_id: str | None = None

    async def resolve(self, tenant_id: str, *, connection_id: str | None = None) -> ResolvedConnection:
        self.last_connection_id = connection_id
        return self._resolved


def _connector(
    fake_chatbot_platform, slug: str | None = "known-slug", secret: str | None = None
) -> DocumentsConnector:
    from app.tools.internal.chatbot_platform_client import ChatbotPlatformClient

    connector = DocumentsConnector(
        credential_resolver=_FakeCredentialResolver(
            config={"chatbot_slug": slug} if slug else {}, secret=secret
        )
    )
    connector._client = ChatbotPlatformClient(base_url=fake_chatbot_platform)
    return connector


def test_query_forwards_the_callers_connection_id_to_the_resolver(fake_chatbot_platform):
    """Multi-Connection Querying foundation: a real regression this test would have caught
    immediately — `ctx.connection_id` used to be silently dropped by every connector."""
    from app.tools.internal.chatbot_platform_client import ChatbotPlatformClient

    resolver = _FakeCredentialResolver(config={"chatbot_slug": "known-slug"})
    connector = DocumentsConnector(credential_resolver=resolver)
    connector._client = ChatbotPlatformClient(base_url=fake_chatbot_platform)

    asyncio.run(connector.query("anything", ConnectorContext(tenant_id="t1", connection_id="conn-42")))
    assert resolver.last_connection_id == "conn-42"


def test_fetch_schema_returns_corpus_identity(fake_chatbot_platform):
    connector = _connector(fake_chatbot_platform)
    schema = asyncio.run(connector.fetch_schema(ConnectorContext(tenant_id="t1")))
    assert schema.connector_type == "documents"
    assert schema.entities[0].name == "Test Bot"
    assert "known-slug" in schema.entities[0].description


def test_query_returns_answer_and_citations_as_data(fake_chatbot_platform):
    connector = _connector(fake_chatbot_platform)
    result = asyncio.run(connector.query("what is the refund policy?", ConnectorContext(tenant_id="t1")))
    assert result.success is True
    assert "refund policy" in result.answer
    assert result.row_count == 1
    assert result.data[0]["filename"] == "handbook.pdf"
    assert result.confidence == 0.9
    assert result.execution_ms == 12 + 340


def test_query_degrades_cleanly_when_no_slug_configured(fake_chatbot_platform):
    connector = _connector(fake_chatbot_platform, slug=None)
    result = asyncio.run(connector.query("anything", ConnectorContext(tenant_id="t1")))
    assert result.success is False
    assert "chatbot_slug" in result.error


def test_query_degrades_cleanly_on_unknown_slug(fake_chatbot_platform):
    connector = _connector(fake_chatbot_platform, slug="does-not-exist")
    result = asyncio.run(connector.query("anything", ConnectorContext(tenant_id="t1")))
    assert result.success is False
    assert result.error


def test_test_connection_reflects_real_reachability(fake_chatbot_platform):
    ok_connector = _connector(fake_chatbot_platform, slug="known-slug")
    assert asyncio.run(ok_connector.test_connection(ConnectorContext(tenant_id="t1"))) is True

    bad_connector = _connector(fake_chatbot_platform, slug="does-not-exist")
    assert asyncio.run(bad_connector.test_connection(ConnectorContext(tenant_id="t1"))) is False


class TestListDocuments:
    def test_returns_real_document_summaries(self, fake_chatbot_platform):
        connector = _connector(fake_chatbot_platform, secret=_REAL_ORG_API_KEY)
        documents = asyncio.run(connector.list_documents(ConnectorContext(tenant_id="t1")))

        assert len(documents) == 2
        ready, failed = documents
        assert ready.filename == "handbook.pdf"
        assert ready.status == "ready"
        assert ready.chunk_count == 42
        assert ready.error_message is None

        assert failed.filename == "broken.docx"
        assert failed.status == "failed"
        assert failed.error_message == "could not extract text"
        assert failed.chunk_count == 0

    def test_raises_when_no_secret_configured(self, fake_chatbot_platform):
        connector = _connector(fake_chatbot_platform, secret=None)
        with pytest.raises(RuntimeError, match="API key"):
            asyncio.run(connector.list_documents(ConnectorContext(tenant_id="t1")))

    def test_raises_when_no_slug_configured(self, fake_chatbot_platform):
        connector = _connector(fake_chatbot_platform, slug=None, secret=_REAL_ORG_API_KEY)
        with pytest.raises(RuntimeError, match="chatbot_slug"):
            asyncio.run(connector.list_documents(ConnectorContext(tenant_id="t1")))

    def test_raises_on_unknown_slug(self, fake_chatbot_platform):
        connector = _connector(fake_chatbot_platform, slug="does-not-exist", secret=_REAL_ORG_API_KEY)
        with pytest.raises(RuntimeError, match="No chatbot"):
            asyncio.run(connector.list_documents(ConnectorContext(tenant_id="t1")))
