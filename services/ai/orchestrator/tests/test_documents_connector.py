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
    def __init__(self, config: dict) -> None:
        self._resolved = ResolvedConnection(config=config)

    async def resolve(self, tenant_id: str) -> ResolvedConnection:
        return self._resolved


def _connector(fake_chatbot_platform, slug: str | None = "known-slug") -> DocumentsConnector:
    from app.tools.internal.chatbot_platform_client import ChatbotPlatformClient

    connector = DocumentsConnector(
        credential_resolver=_FakeCredentialResolver(
            config={"chatbot_slug": slug} if slug else {}
        )
    )
    connector._client = ChatbotPlatformClient(base_url=fake_chatbot_platform)
    return connector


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
