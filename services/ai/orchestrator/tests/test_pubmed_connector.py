"""
Real end-to-end exercise of PubmedConnector against an actual local HTTP server serving
realistic-shaped esearch/esummary fixtures — mirrors test_rest_api_connector.py/
test_fhir_connector.py's exact convention. NOT the live NCBI API, which is reserved for E2E
verification. Only the LLM summarization call is faked (no LLM provider is configured in this dev
environment), matching every other connector test in this suite.
"""

import asyncio
import threading

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.tools.connectors.base import ConnectorContext
from app.tools.connectors.pubmed import PubmedConnector, _flatten_article

_ESEARCH_RESULT = {"esearchresult": {"idlist": ["111", "222"], "count": "2"}}

_ESEARCH_EMPTY = {"esearchresult": {"idlist": [], "count": "0"}}

_ESUMMARY_RESULT = {
    "result": {
        "uids": ["111", "222"],
        "111": {
            "title": "Diabetes management in primary care",
            "fulljournalname": "Journal of Primary Care",
            "source": "J Prim Care",
            "pubdate": "2026 Aug",
            "authors": [{"name": "Smith J", "authtype": "Author", "clusterid": ""}],
            "articleids": [{"idtype": "doi", "idtypen": 3, "value": "10.1234/abc"}],
            "pubtype": ["Journal Article", "Systematic Review"],
        },
        "222": {
            "title": "A second real article",
            "fulljournalname": "Another Journal",
            "source": "Another J",
            "pubdate": "2025 Dec",
            "authors": [],
            "articleids": [],
            "pubtype": ["Journal Article"],
        },
    }
}


@pytest.fixture(scope="module")
def fake_ncbi_server():
    app = FastAPI()

    @app.get("/esearch.fcgi")
    async def esearch(term: str = ""):
        if term == "empty":
            return _ESEARCH_EMPTY
        return _ESEARCH_RESULT

    @app.get("/esummary.fcgi")
    async def esummary():
        return _ESUMMARY_RESULT

    config = uvicorn.Config(app, host="127.0.0.1", port=8973, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    async def wait_ready():
        for _ in range(100):
            if server.started:
                return
            await asyncio.sleep(0.02)
        raise RuntimeError("fake NCBI server did not start")

    asyncio.run(wait_ready())
    yield "http://127.0.0.1:8973"
    server.should_exit = True
    thread.join(timeout=5)


class _FakeRouter:
    def __init__(self, answer: str) -> None:
        self._answer = answer

    async def generate(self, prompt, task, temperature=0.0):
        return self._answer


@pytest.fixture
def flaky_ncbi_server():
    """A real local server that returns a real 429 on its first 2 requests then succeeds — proves
    `_get_with_retry` actually retries rather than merely existing. Its own request counter is
    reset per-test (function-scoped), unlike `fake_ncbi_server` (module-scoped)."""
    app = FastAPI()
    state = {"esearch_calls": 0}

    @app.get("/esearch.fcgi")
    async def esearch():
        state["esearch_calls"] += 1
        if state["esearch_calls"] <= 2:
            return JSONResponse(status_code=429, content={"error": "rate limited"})
        return _ESEARCH_RESULT

    @app.get("/esummary.fcgi")
    async def esummary():
        return _ESUMMARY_RESULT

    config = uvicorn.Config(app, host="127.0.0.1", port=8974, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    async def wait_ready():
        for _ in range(100):
            if server.started:
                return
            await asyncio.sleep(0.02)
        raise RuntimeError("flaky NCBI server did not start")

    asyncio.run(wait_ready())
    yield "http://127.0.0.1:8974", state
    server.should_exit = True
    thread.join(timeout=5)


def test_flatten_article_extracts_doi_and_joins_authors():
    row = _flatten_article("111", _ESUMMARY_RESULT["result"]["111"])
    assert row == {
        "pmid": "111",
        "title": "Diabetes management in primary care",
        "journal": "Journal of Primary Care",
        "pubdate": "2026 Aug",
        "authors": "Smith J",
        "doi": "10.1234/abc",
        "pubtypes": "Journal Article, Systematic Review",
    }


def test_flatten_article_with_no_doi_and_no_authors():
    row = _flatten_article("222", _ESUMMARY_RESULT["result"]["222"])
    assert row["doi"] is None
    assert row["authors"] == ""


def test_fetch_schema_returns_fixed_pubmed_article_shape():
    connector = PubmedConnector()
    ctx = ConnectorContext(tenant_id="t1")
    schema = asyncio.run(connector.fetch_schema(ctx))

    assert schema.connector_type == "pubmed"
    assert len(schema.entities) == 1
    assert schema.entities[0].name == "PubMedArticle"
    field_names = {f["name"] for f in schema.entities[0].fields}
    assert field_names == {"pmid", "title", "journal", "pubdate", "authors", "doi", "pubtypes"}


def test_query_calls_real_endpoints_and_flattens_results(fake_ncbi_server, monkeypatch):
    connector = PubmedConnector(base_url=fake_ncbi_server)
    fake_router = _FakeRouter(answer="Two real articles on diabetes management were found.")
    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake_router)

    ctx = ConnectorContext(tenant_id="t1")
    result = asyncio.run(connector.query("diabetes management", ctx))

    assert result.success is True
    assert result.row_count == 2
    assert result.data[0]["pmid"] == "111"
    assert result.data[0]["doi"] == "10.1234/abc"
    assert result.answer == "Two real articles on diabetes management were found."
    assert result.confidence == 0.8


def test_query_retries_on_real_429_and_succeeds(flaky_ncbi_server, monkeypatch):
    base_url, state = flaky_ncbi_server
    monkeypatch.setattr("app.tools.connectors.pubmed._RETRY_BACKOFF_SECONDS", 0.01)  # keep the test fast
    connector = PubmedConnector(base_url=base_url)
    fake_router = _FakeRouter(answer="ok")
    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake_router)

    ctx = ConnectorContext(tenant_id="t1")
    result = asyncio.run(connector.query("diabetes management", ctx))

    assert result.success is True
    assert result.row_count == 2
    assert state["esearch_calls"] == 3  # 2 real 429s, then the successful 3rd attempt


def test_query_returns_success_with_empty_data_for_no_results(fake_ncbi_server):
    connector = PubmedConnector(base_url=fake_ncbi_server)
    ctx = ConnectorContext(tenant_id="t1")
    result = asyncio.run(connector.query("empty", ctx))

    assert result.success is True
    assert result.row_count == 0
    assert result.data == []
    assert "No PubMed articles" in result.answer


def test_query_degrades_cleanly_when_llm_unavailable(fake_ncbi_server):
    # No monkeypatch of get_model_router -> the real one runs, and with no LLM providers
    # configured in this dev environment it raises, which must degrade the summary only — the
    # search itself already succeeded.
    connector = PubmedConnector(base_url=fake_ncbi_server)
    ctx = ConnectorContext(tenant_id="t1")
    result = asyncio.run(connector.query("diabetes management", ctx))

    assert result.success is True
    assert result.row_count == 2
    assert "Found 2 PubMed article(s)" in result.answer


def test_query_degrades_cleanly_on_transport_failure():
    connector = PubmedConnector(base_url="http://127.0.0.1:1")  # nothing listens here
    ctx = ConnectorContext(tenant_id="t1")
    result = asyncio.run(connector.query("anything", ctx))

    assert result.success is False
    assert result.error


def test_test_connection_true_against_real_fake_server(fake_ncbi_server):
    connector = PubmedConnector(base_url=fake_ncbi_server)
    ctx = ConnectorContext(tenant_id="t1")
    assert asyncio.run(connector.test_connection(ctx)) is True


def test_test_connection_false_when_unreachable():
    connector = PubmedConnector(base_url="http://127.0.0.1:1")
    ctx = ConnectorContext(tenant_id="t1")
    assert asyncio.run(connector.test_connection(ctx)) is False
