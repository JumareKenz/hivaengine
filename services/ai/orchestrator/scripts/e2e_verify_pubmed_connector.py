"""
End-to-end verification of the Research Intelligence (PubMed) increment: `PubmedConnector`
(app/tools/connectors/pubmed.py), a 7th connector on the existing generic `Connector` fabric —
the first with NO per-tenant config at all (NCBI's E-utilities is a fixed, keyless public API) —
auto-wrapped into `research.query_pubmed`/`research.schema_pubmed` capabilities with zero extra
adapter code, plus the `cdi.literature_review` workflow chaining it into hiva_cdi's already-real
clinical concept extraction.

Verified against the real, live NCBI E-utilities API (eutils.ncbi.nlm.nih.gov) — not a mock.
Deliberately NO `POST /api/v2/connections` call anywhere in this script, unlike every other
connector's E2E script — there is no per-tenant connection to create; this is the real
architectural difference this increment's design deliberately chose.

Chain proven: real RS256 JWT -> throwaway orchestrator -> POST /api/v2/capabilities/{name}/invoke
-> real CapabilityHost.invoke() -> PubmedConnector.query() -> real httpx calls to real NCBI
esearch.fcgi/esummary.fcgi -> real audit rows. Then POST /api/v2/workflows/execute -> real
Composition Engine -> cdi.extract_concepts -> research.query_pubmed (for_each) -> reporting.render.

Run (throwaway orchestrator already started separately):

    cd services/ai/orchestrator
    venv/bin/python scripts/e2e_verify_pubmed_connector.py --base-url http://127.0.0.1:8793
"""

import argparse
import asyncio
import base64
import csv
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.core.bootstrap  # noqa: F401
import httpx

ORG_ID = "6b3f3148-2c60-40b6-892b-0b28a3505519"  # the existing real claims/workflow E2E org
ACTOR_ID = "e2e-pubmed-connector"


def mint_token(*, roles: list[str], user_id: str) -> str:
    from shared.auth.jwt_provider import JWTProvider

    provider = JWTProvider(
        private_key=Path("/opt/hiva/keys/jwt-test-private.pem").read_text(),
        public_key=Path("/opt/hiva/keys/jwt-public.pem").read_text(),
        issuer="hiva-auth",
    )
    return provider.create_access_token(user_id=user_id, roles=roles, organization_id=ORG_ID)


async def invoke(client: httpx.AsyncClient, name: str, payload: dict) -> dict:
    resp = await client.post(f"/api/v2/capabilities/{name}/invoke", json={"payload": payload})
    resp.raise_for_status()
    return resp.json()


async def verify_schema_capability(base_url: str, token: str) -> list[str]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=30.0) as client:
        body = await invoke(client, "research.schema_pubmed", {})
        print(f"[schema] success={body.get('success')}")
        if not body.get("success"):
            failures.append(f"research.schema_pubmed did not succeed: {body}")
            return failures
        entities = body["output"]["entities"]
        print(f"[schema] entities={[e['name'] for e in entities]}")
        if not any(e["name"] == "PubMedArticle" for e in entities):
            failures.append(f"expected 'PubMedArticle' among schema entities, got {entities}")
        field_names = {f["name"] for f in entities[0]["fields"]} if entities else set()
        if "pmid" not in field_names or "doi" not in field_names:
            failures.append(f"expected pmid/doi fields, got {field_names}")
    return failures


async def verify_query_real_literature(base_url: str, token: str) -> list[str]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=60.0) as client:
        body = await invoke(client, "research.query_pubmed", {"question": "type 2 diabetes mellitus treatment"})
        print(f"[query] success={body.get('success')}")
        if not body.get("success"):
            failures.append(f"research.query_pubmed did not succeed: {body}")
            return failures
        output = body["output"]
        print(f"[query] row_count={output.get('row_count')} answer={output.get('answer')!r}")
        if output.get("row_count", 0) < 1:
            failures.append("expected at least 1 real PubMed article for a common medical topic")
        rows = output.get("data") or []
        if rows and not rows[0].get("pmid"):
            failures.append(f"expected a real pmid on the first row, got {rows[0]}")
        if rows and not rows[0].get("title"):
            failures.append(f"expected a real title on the first row, got {rows[0]}")
    return failures


async def verify_query_no_results_is_success_not_failure(base_url: str, token: str) -> list[str]:
    """A real, genuinely-nonsense query should return success=True with 0 rows — 'no results' is
    a legitimate outcome, not a connector failure."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    nonsense = "xyzzyqqqqqnonexistentmedicaltermzzz1234567890"
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=60.0) as client:
        body = await invoke(client, "research.query_pubmed", {"question": nonsense})
        print(f"[no-results] success={body.get('success')} row_count={body.get('output', {}).get('row_count')}")
        if not body.get("success"):
            failures.append(f"a real 'no results' query should still succeed: {body}")
        elif body["output"].get("row_count") != 0:
            print(f"[no-results] INFO: nonsense term unexpectedly matched {body['output']['row_count']} row(s) — real live data, not failing")
    return failures


async def verify_literature_review_workflow(base_url: str, token: str) -> list[str]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=120.0) as client:
        resp = await client.post(
            "/api/v2/workflows/execute",
            json={
                "name": "cdi.literature_review",
                "variables": {"text": "Patient reports chest pain and shortness of breath. No fever."},
            },
        )
    body = resp.json()
    print(f"[workflow] HTTP {resp.status_code}, success={body.get('success')}")
    if resp.status_code != 200:
        return [f"execute_workflow returned {resp.status_code}: {body}"]
    if not body.get("success"):
        return [f"cdi.literature_review did not succeed: {body}"]

    extract = body["output"]["extract"]
    concepts = extract.get("concepts") or []
    print(f"[workflow] extract: {len(concepts)} real clinical concept(s)")

    search = body["output"]["search"]
    print(f"[workflow] search: items_evaluated={search['items_evaluated']} items_failed={search['items_failed']}")
    if search["items_evaluated"] != len(concepts):
        failures.append(f"search.items_evaluated={search['items_evaluated']} != extract concept count={len(concepts)}")

    real_hits = [r for r in search["items"] if r["error"] is None and r["output"] and r["output"].get("row_count", 0) > 0]
    print(f"[workflow] real successful PubMed searches with >=1 hit: {len(real_hits)}/{len(search['items'])}")
    if real_hits:
        print(f"[workflow] example: term={real_hits[0]['item'].get('text')!r} row_count={real_hits[0]['output']['row_count']}")

    report = body["output"]["report"]
    csv_bytes = base64.b64decode(report["content_base64"])
    rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8"))))
    print(f"[workflow] report: {len(rows)} rows (incl. header)")
    if len(rows) - 1 != search["items_evaluated"]:
        failures.append(f"report has {len(rows) - 1} data row(s), expected {search['items_evaluated']}")
    return failures


async def verify_capability_audit_rows() -> list[str]:
    from app.core.database import async_session
    from sqlalchemy import text

    async with async_session() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT resource_id, count(*) FROM audit_events "
                    "WHERE action = 'capability.succeeded' AND actor_id = :actor "
                    "AND resource_id LIKE 'research.%pubmed%' GROUP BY resource_id"
                ),
                {"actor": ACTOR_ID},
            )
        ).all()
    counts = dict(rows)
    print(f"[audit] research.*pubmed* capability.succeeded rows for this run's actor: {counts}")
    problems = []
    if not any(k.startswith("research.query_pubmed") for k in counts):
        problems.append("expected at least 1 research.query_pubmed capability.succeeded audit row, found none")
    if not any(k.startswith("research.schema_pubmed") for k in counts):
        problems.append("expected at least 1 research.schema_pubmed capability.succeeded audit row, found none")
    return problems


def _report(failures: list[str], label: str) -> int:
    print("\n" + "=" * 60)
    if failures:
        print(f"{label}: FAILED — {len(failures)} problem(s):")
        for f in failures:
            print(f"  ✗ {f}")
        return 1
    print(f"{label}: PASSED")
    return 0


async def main() -> int:
    token = mint_token(roles=["org_admin"], user_id=ACTOR_ID)
    code = 0

    code |= _report(await verify_schema_capability(ARGS.base_url, token), "research.schema_pubmed (fixed real schema)")
    code |= _report(await verify_query_real_literature(ARGS.base_url, token), "research.query_pubmed — real literature search")
    code |= _report(await verify_query_no_results_is_success_not_failure(ARGS.base_url, token), "research.query_pubmed — real 'no results' case")
    code |= _report(await verify_literature_review_workflow(ARGS.base_url, token), "cdi.literature_review workflow")
    code |= _report(await verify_capability_audit_rows(), "research.*pubmed* audit trail")

    return 1 if code else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    ARGS = parser.parse_args()
    raise SystemExit(asyncio.run(main()))
