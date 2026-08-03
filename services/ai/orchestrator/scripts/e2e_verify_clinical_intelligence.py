"""
End-to-end verification of the Clinical Documentation Intelligence increment: real
`Icd10LoincTerminologyProvider` (ICD-10-CM/PCS public-domain CMS/CDC data + the user's real,
licensed LOINC Table Core download) and real `OpenMedContextNlpEngine` (OpenMed NER + medspacy
ConText), registered as `cdi.terminology_lookup`/`cdi.extract_concepts`
(app/fabric/registry.py's `register_clinical_intelligence`).

Chain proven: real RS256 JWT -> throwaway orchestrator -> POST /api/v2/capabilities/{name}/invoke
(the single uniform invocation path, app/api/v2/capabilities.py) -> real CapabilityHost.invoke()
-> the real bundled terminology data / real OpenMed+medspacy inference -> real audit rows.

Requires `NLTK_DISABLE_IMPORT_SECURITY=1` in the launch environment for cdi.extract_concepts to
register at all — see hiva_cdi/src/hiva_cdi/nlp_openmed_context.py's own deployment note for why
(nltk's CWE-427 import-security hook blocks `regex` when a venv is nested under the project root,
this codebase's own layout; PYTHONSAFEPATH=1, nltk's own suggested fix, does NOT work for this
specific layout — verified live before writing this script).

Run (throwaway orchestrator already started separately):

    cd services/ai/orchestrator
    NLTK_DISABLE_IMPORT_SECURITY=1 JWT_PUBLIC_KEY_PATH=/tmp/jwt-test-public.pem \
        venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8792

    venv/bin/python scripts/e2e_verify_clinical_intelligence.py --base-url http://127.0.0.1:8792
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
ACTOR_ID = "e2e-clinical-intelligence"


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


async def verify_terminology_lookup(base_url: str, token: str) -> list[str]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=30.0) as client:
        cases = [
            ("icd10cm", "A000", "cholerae"),
            ("icd10pcs", "0016070", "bypass"),
            ("loinc", "100000-9", "loinc"),
        ]
        for system, code, expected_substring in cases:
            body = await invoke(client, "cdi.terminology_lookup", {"system": system, "code": code})
            print(f"[terminology] {system}/{code}: success={body.get('success')} result={body.get('output', {}).get('result')}")
            if not body.get("success"):
                failures.append(f"{system}/{code} did not succeed: {body}")
                continue
            result = body["output"]["result"]
            if result is None:
                failures.append(f"{system}/{code}: expected a real result, got None")
            elif expected_substring not in result["display"].lower():
                failures.append(f"{system}/{code}: expected {expected_substring!r} in display, got {result['display']!r}")

        unknown = await invoke(client, "cdi.terminology_lookup", {"system": "icd10cm", "code": "ZZZ999"})
        print(f"[terminology] unknown code: result={unknown.get('output', {}).get('result')}")
        if unknown.get("output", {}).get("result") is not None:
            failures.append(f"unknown code should return null, got {unknown['output']['result']}")
    return failures


async def verify_extract_concepts(base_url: str, token: str) -> list[str]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=60.0) as client:
        cases = [
            ("Patient has no chest pain.", "negated", True),
            ("Patient has a history of diabetes.", "temporality", "historical"),
            ("Family history of breast cancer.", "attribution", "family_member"),
        ]
        for text, field, expected in cases:
            body = await invoke(client, "cdi.extract_concepts", {"text": text})
            print(f"[nlp] {text!r}: success={body.get('success')} concepts={body.get('output', {}).get('concepts')}")
            if not body.get("success"):
                failures.append(f"{text!r} did not succeed: {body}")
                continue
            concepts = body["output"]["concepts"]
            if not concepts:
                failures.append(f"{text!r}: expected at least 1 concept, got none")
                continue
            if not any(c[field] == expected for c in concepts):
                failures.append(f"{text!r}: expected some concept with {field}={expected!r}, got {concepts}")
            if not all(c["concept_id"] is None for c in concepts):
                failures.append(f"{text!r}: expected concept_id=None on every concept (explicit scope decision), got {concepts}")
    return failures


async def verify_capability_audit_rows() -> list[str]:
    """The graph path must really go through CapabilityHost.invoke() — not a bypass — proven by
    real capability.invoked/capability.succeeded audit rows for this run's actor, same table
    every other e2e script in this repo already verifies."""
    from app.core.database import async_session
    from sqlalchemy import text

    async with async_session() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT resource_id, count(*) FROM audit_events "
                    "WHERE action = 'capability.succeeded' AND actor_id = :actor "
                    "AND resource_id LIKE 'cdi.%' GROUP BY resource_id"
                ),
                {"actor": ACTOR_ID},
            )
        ).all()
    counts = dict(rows)
    print(f"[audit] cdi.* capability.succeeded rows for this run's actor: {counts}")
    problems = []
    if not any(k.startswith("cdi.terminology_lookup") for k in counts):
        problems.append("expected at least 1 cdi.terminology_lookup capability.succeeded audit row, found none")
    if not any(k.startswith("cdi.extract_concepts") for k in counts):
        problems.append("expected at least 1 cdi.extract_concepts capability.succeeded audit row, found none")
    return problems


async def verify_terminology_search(base_url: str, token: str) -> list[str]:
    """cdi.terminology_search — the Clinical Note Review increment's new capability, wrapping
    TerminologyProvider.search() (already real, already unit-tested) as its own capability for
    the first time. Real candidate search against the real bundled ICD-10-CM data."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=30.0) as client:
        body = await invoke(client, "cdi.terminology_search", {"system": "icd10cm", "term": "chest pain", "limit": 5})
        print(f"[search] success={body.get('success')} results={body.get('output', {}).get('results')}")
        if not body.get("success"):
            failures.append(f"cdi.terminology_search did not succeed: {body}")
        else:
            results = body["output"]["results"]
            if not results:
                failures.append("expected at least 1 candidate match for 'chest pain', got none")
            elif not all("chest pain" in r["display"].lower() for r in results):
                failures.append(f"expected every result's display to contain 'chest pain', got {results}")
    return failures


async def verify_clinical_note_review_workflow(base_url: str, token: str) -> list[str]:
    """The Clinical Note Review workflow (app/fabric/workflows.py's `_clinical_note_review`):
    extract -> for_each candidates -> report, the first time cdi.extract_concepts and
    cdi.terminology_search have ever been chained. Reuses this increment's own proven ConText
    sentence (negation) so the extraction step is guaranteed to find something real to fan out
    over, rather than risking an empty-extraction run that wouldn't exercise for_each at all."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=90.0) as client:
        resp = await client.post(
            "/api/v2/workflows/execute",
            json={
                "name": "cdi.clinical_note_review",
                "variables": {"text": "Patient has no chest pain.", "system": "icd10cm"},
            },
        )
    body = resp.json()
    print(f"[workflow] HTTP {resp.status_code}, success={body.get('success')}")
    if resp.status_code != 200:
        return [f"execute_workflow returned {resp.status_code}: {body}"]
    if not body.get("success"):
        return [f"cdi.clinical_note_review did not succeed: {body}"]

    extract = body["output"]["extract"]
    print(f"[workflow] extract.concepts: {extract['concepts']}")
    if extract["count"] < 1:
        failures.append("expected at least 1 extracted concept from a real negated sentence, got 0")
    elif not extract["concepts"][0]["negated"]:
        failures.append(f"expected the extracted concept to be negated (real ConText result), got {extract['concepts'][0]}")

    candidates = body["output"]["candidates"]
    print(f"[workflow] candidates: items_evaluated={candidates['items_evaluated']} items_failed={candidates['items_failed']}")
    if candidates["items_evaluated"] != extract["count"]:
        failures.append(f"candidates.items_evaluated={candidates['items_evaluated']} != extract.count={extract['count']}")

    report = body["output"]["report"]
    csv_bytes = base64.b64decode(report["content_base64"])
    rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8"))))
    print(f"[workflow] report: {len(rows)} rows (incl. header): {rows[0] if rows else None}")
    if len(rows) - 1 != extract["count"]:
        failures.append(f"report has {len(rows) - 1} data row(s), expected {extract['count']}")
    return failures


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

    code |= _report(await verify_terminology_lookup(ARGS.base_url, token), "cdi.terminology_lookup (real ICD-10-CM/PCS/LOINC data)")
    code |= _report(await verify_terminology_search(ARGS.base_url, token), "cdi.terminology_search (real candidate search)")
    code |= _report(await verify_extract_concepts(ARGS.base_url, token), "cdi.extract_concepts (real OpenMed+medspacy ConText)")
    code |= _report(await verify_clinical_note_review_workflow(ARGS.base_url, token), "cdi.clinical_note_review workflow (extract -> for_each candidates -> report)")
    code |= _report(await verify_capability_audit_rows(), "cdi.* audit trail")

    return 1 if code else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    ARGS = parser.parse_args()
    raise SystemExit(asyncio.run(main()))
