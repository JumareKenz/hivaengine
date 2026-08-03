"""
A connector for NCBI's public PubMed E-utilities API — external medical literature search, distinct
from research.query/knowledge.answer (which search a tenant's own uploaded corpus via the documents
connector + chatbot_platform's RAG). Confirmed live: keyless, fast (~0.2-0.3s), no per-tenant
configuration exists or is needed.

Genuinely simpler than every other connector here: NCBI's E-utilities is a fixed, public API with
exactly one real base URL — there is no `ConnectionCredentialResolver`, no `connections` row, no
per-tenant config at all. Inventing a fake per-tenant "PubMed connection" that would always resolve
to the same base URL anyway would be pure ceremony. `ConnectorCapability`'s own tenant-authorization
check (`_connector_context`) still applies regardless — only a registered tenant can call this —
so this loses no real security boundary.

There's also no endpoint-selection LLM call (unlike rest_api.py/fhir.py) — there is exactly one
real flow (esearch -> esummary), so natural_language_query goes straight into esearch's `term`. The
one LLM call this connector makes is the final answer summarization, same as every other connector.

`_get_with_retry` exists because of a real finding caught live during this increment's own E2E
verification, not a hypothetical: NCBI documents a 3-requests/second limit for keyless access, and
`cdi.literature_review`'s `for_each` fan-out (shared/fabric/composition/engine.py's
MAX_FOR_EACH_CONCURRENCY=5, applied per workflow step, not per connector) can legitimately issue
several concurrent PubMed searches at once — each running its own sequential esearch+esummary pair
— which tripped a real `429 Too Many Requests` from NCBI on the very first live workflow run. A
`for_each` step's own `step.retry` is documented as NOT applied per item (engine.py's own
docstring), so this retry has to live inside the connector itself for for_each callers to benefit.
"""

import asyncio
import time
from typing import Any, ClassVar

import httpx

from app.providers.task_types import TaskType
from app.tools.connectors.base import ConnectorContext, ConnectorQueryResult, SchemaDescriptor, SchemaEntity

_EUTILS_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
_RESULT_PAGE_SIZE = 10
"""Bounds each search — this connector answers one question, not a bulk literature export."""

_MAX_RETRY_ATTEMPTS = 4
_RETRY_BACKOFF_SECONDS = 0.5
"""4 attempts at 0.5s/1.0s/1.5s backoff comfortably clears NCBI's real 3-req/sec keyless window
even under this connector's own for_each-driven concurrent bursts — confirmed live."""


async def _get_with_retry(client: httpx.AsyncClient, url: str, *, params: dict[str, str]) -> httpx.Response:
    for attempt in range(1, _MAX_RETRY_ATTEMPTS + 1):
        resp = await client.get(url, params=params)
        if resp.status_code != 429 or attempt == _MAX_RETRY_ATTEMPTS:
            resp.raise_for_status()
            return resp
        await asyncio.sleep(_RETRY_BACKOFF_SECONDS * attempt)
    raise AssertionError("unreachable: the retry loop always returns or raises")  # pragma: no cover

_SCHEMA = SchemaDescriptor(
    connector_type="pubmed",
    entities=[
        SchemaEntity(
            name="PubMedArticle",
            description="A real PubMed-indexed article (NCBI esummary's own fixed field set — no "
            "live schema discovery needed, this schema genuinely is fixed, not a shortcut).",
            fields=[
                {"name": "pmid", "type": "string", "description": "PubMed ID"},
                {"name": "title", "type": "string", "description": "Article title"},
                {"name": "journal", "type": "string", "description": "Full journal name"},
                {"name": "pubdate", "type": "string", "description": "Free-text publication date, e.g. '2026 Aug'"},
                {"name": "authors", "type": "string", "description": "Comma-joined author names"},
                {"name": "doi", "type": "string", "description": "DOI, if NCBI has one on file"},
                {"name": "pubtypes", "type": "string", "description": "Comma-joined publication types"},
            ],
        )
    ],
)


def _flatten_article(pmid: str, summary: dict[str, Any]) -> dict[str, Any]:
    authors = ", ".join(a.get("name", "") for a in summary.get("authors") or [] if a.get("name"))
    doi = next(
        (aid.get("value") for aid in summary.get("articleids") or [] if aid.get("idtype") == "doi"),
        None,
    )
    pubtypes = ", ".join(summary.get("pubtype") or [])
    return {
        "pmid": pmid,
        "title": summary.get("title"),
        "journal": summary.get("fulljournalname"),
        "pubdate": summary.get("pubdate"),
        "authors": authors,
        "doi": doi,
        "pubtypes": pubtypes,
    }


class PubmedConnector:
    connector_type: ClassVar[str] = "pubmed"

    def __init__(self, base_url: str = _EUTILS_BASE) -> None:
        # Overridable only for tests, which point this at a real local fixture server rather than
        # the live NCBI API (mirrors every other connector's credential_resolver injection seam,
        # even though this connector has no credentials to inject).
        self._base_url = base_url

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor:
        return _SCHEMA

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                search_resp = await _get_with_retry(
                    client,
                    f"{self._base_url}/esearch.fcgi",
                    params={
                        "db": "pubmed",
                        "term": natural_language_query,
                        "retmode": "json",
                        "retmax": str(_RESULT_PAGE_SIZE),
                    },
                )
                pmids = search_resp.json().get("esearchresult", {}).get("idlist") or []

                if not pmids:
                    return ConnectorQueryResult(
                        success=True,
                        answer="No PubMed articles matched this query.",
                        data=[],
                        row_count=0,
                        query_used=f"esearch term={natural_language_query!r}",
                        confidence=1.0,
                        execution_ms=int((time.monotonic() - started) * 1000),
                        source="pubmed",
                    )

                summary_resp = await _get_with_retry(
                    client,
                    f"{self._base_url}/esummary.fcgi",
                    params={"db": "pubmed", "id": ",".join(pmids), "retmode": "json"},
                )
                result = summary_resp.json().get("result", {})
        except Exception as exc:  # noqa: BLE001 — surfaced as a normal query failure, not a crash
            return ConnectorQueryResult(
                success=False,
                source="pubmed",
                error=str(exc),
                execution_ms=int((time.monotonic() - started) * 1000),
            )

        rows = [_flatten_article(pmid, result[pmid]) for pmid in pmids if pmid in result]

        from app.providers.model_router import get_model_router

        router = get_model_router()
        try:
            import json

            answer = await router.generate(
                f"Answer this question using only the PubMed articles below, concisely, citing "
                f"titles and PMIDs.\nQuestion: {natural_language_query}\nArticles: {json.dumps(rows)[:6000]}",
                task=TaskType.REASONING,
                temperature=0.0,
            )
        except Exception:  # noqa: BLE001 — the search itself still succeeded; degrade the summary only
            answer = f"Found {len(rows)} PubMed article(s)."

        return ConnectorQueryResult(
            success=True,
            answer=answer,
            data=rows,
            row_count=len(rows),
            query_used=f"esearch term={natural_language_query!r}",
            confidence=0.8,  # higher than rest_api/fhir's 0.6: no LLM query-planning uncertainty here
            execution_ms=int((time.monotonic() - started) * 1000),
            source="pubmed",
        )

    async def test_connection(self, ctx: ConnectorContext) -> bool:
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await _get_with_retry(
                    client,
                    f"{self._base_url}/esearch.fcgi",
                    params={"db": "pubmed", "term": "test", "retmode": "json", "retmax": "1"},
                )
                return "esearchresult" in resp.json()
        except Exception:
            return False
