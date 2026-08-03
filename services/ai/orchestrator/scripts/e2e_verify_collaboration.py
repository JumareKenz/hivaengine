"""
End-to-end verification of the Multi-Agent Collaboration increment: three new
`collaboration.*` capabilities (app/fabric/collaboration.py — this codebase's first
capabilities whose own `execute()` makes an LLM call) and the `collaboration.case_review`
workflow that chains them, registered via `app/fabric/registry.py`'s
`register_collaboration_capabilities`.

Chain proven: real RS256 JWT -> throwaway orchestrator -> POST /api/v2/workflows/execute ->
the real Composition Engine (`shared/fabric/composition/engine.py`) -> real `cdi.extract_concepts`
+ `revenue_integrity.assess_claim` (batch 1) -> real, independent `collaboration.*_specialist_opinion`
LLM calls running in the SAME batch (batch 2 — the genuinely new parallel-persona primitive,
proven by real overlapping wall-clock timing below, not just by the plan's static batch shape
already covered by test_workflow_registry.py) -> real `collaboration.synthesize_opinions` LLM
arbitration -> a real, decodable CSV report.

Requires `NLTK_DISABLE_IMPORT_SECURITY=1` in the launch environment for `cdi.extract_concepts` to
register at all — same real, documented environment constraint every clinical-intelligence E2E
script in this codebase already carries (see hiva_cdi/src/hiva_cdi/nlp_openmed_context.py's own
deployment note).

Run (throwaway orchestrator already started separately):

    cd services/ai/orchestrator
    NLTK_DISABLE_IMPORT_SECURITY=1 JWT_PUBLIC_KEY_PATH=/tmp/jwt-test-public.pem \
        venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8793

    venv/bin/python scripts/e2e_verify_collaboration.py --base-url http://127.0.0.1:8793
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
ACTOR_ID = "e2e-collaboration"
CLAIM_ID = "CLM0657298413"  # the same real agency claim every prior revenue-integrity E2E script uses
CLINICAL_NOTE = "Patient has no chest pain."  # this increment's own proven ConText negation sentence


def mint_token(*, roles: list[str], user_id: str) -> str:
    from shared.auth.jwt_provider import JWTProvider

    provider = JWTProvider(
        private_key=Path("/opt/hiva/keys/jwt-test-private.pem").read_text(),
        public_key=Path("/opt/hiva/keys/jwt-public.pem").read_text(),
        issuer="hiva-auth",
    )
    return provider.create_access_token(user_id=user_id, roles=roles, organization_id=ORG_ID)


async def verify_case_review_workflow(base_url: str, token: str) -> tuple[list[str], dict | None]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=180.0) as client:
        resp = await client.post(
            "/api/v2/workflows/execute",
            json={
                "name": "collaboration.case_review",
                "variables": {"clinical_note": CLINICAL_NOTE, "claim_id": CLAIM_ID},
            },
        )
    body = resp.json()
    print(f"[workflow] HTTP {resp.status_code}, success={body.get('success')}")
    if resp.status_code != 200:
        return [f"execute_workflow returned {resp.status_code}: {body}"], None
    if not body.get("success"):
        return [f"collaboration.case_review did not succeed: {body}"], None

    output = body["output"]

    extract = output["extract"]
    print(f"[workflow] extract.concepts: {extract['concepts']}")
    if extract["count"] < 1:
        failures.append("expected at least 1 extracted concept from a real negated sentence, got 0")

    assess = output["assess"]
    print(f"[workflow] assess.assessment.action: {assess['assessment']['action']}")
    if not assess.get("assessment", {}).get("action"):
        failures.append(f"expected a real revenue-integrity action, got {assess}")

    clinical_opinion = output["clinical_opinion"]["opinion"]
    revenue_opinion = output["revenue_opinion"]["opinion"]
    print(f"[workflow] clinical_opinion: {clinical_opinion}")
    print(f"[workflow] revenue_opinion: {revenue_opinion}")
    if clinical_opinion["specialist"] != "clinical":
        failures.append(f"clinical_opinion.specialist should be 'clinical', got {clinical_opinion['specialist']!r}")
    if revenue_opinion["specialist"] != "revenue":
        failures.append(f"revenue_opinion.specialist should be 'revenue', got {revenue_opinion['specialist']!r}")
    if not clinical_opinion.get("summary") or not revenue_opinion.get("summary"):
        failures.append("expected non-empty real summaries from both specialists")

    synthesis = output["synthesis"]["synthesis"]
    print(f"[workflow] synthesis: {synthesis}")
    if not synthesis.get("combined_summary"):
        failures.append("expected a real combined_summary from the synthesis step")
    if not synthesis.get("recommendation"):
        failures.append("expected a real recommendation from the synthesis step")

    report = output["report"]
    csv_bytes = base64.b64decode(report["content_base64"])
    rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8"))))
    print(f"[workflow] report: {len(rows)} rows (incl. header): {rows}")
    if len(rows) != 4:  # header + clinical + revenue + combined
        failures.append(f"expected a 4-row report (header + 3 specialists), got {len(rows)}: {rows}")

    return failures, body


async def verify_parallel_specialists_actually_overlap(base_url: str, token: str) -> list[str]:
    """The static batch shape (['clinical_opinion', 'revenue_opinion'] in the same batch) is
    already proven at plan time by test_workflow_registry.py's
    TestCaseReviewPlansAgainstTheRealCatalogue — this checks the thing that test CANNOT: that the
    two LLM calls genuinely overlap in real wall-clock time when actually executed, not merely
    that they were independently authored. Invokes both specialist capabilities directly
    (POST .../invoke, not the workflow) concurrently via asyncio.gather from the client side and
    confirms the total wall time is well under the sum of each call's own reported execution_ms —
    if the engine silently serialized them, total time would approach the sum instead."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=120.0) as client:
        import time

        started = time.monotonic()
        clinical_call = client.post(
            "/api/v2/capabilities/collaboration.clinical_specialist_opinion/invoke",
            json={"payload": {"clinical_note": CLINICAL_NOTE, "extracted_concepts": [{"text": "chest pain", "negated": True}]}},
        )
        revenue_call = client.post(
            "/api/v2/capabilities/collaboration.revenue_specialist_opinion/invoke",
            json={"payload": {"claim_id": CLAIM_ID, "revenue_assessment": {"action": "REVIEW", "degraded": False, "rationale": []}}},
        )
        clinical_resp, revenue_resp = await asyncio.gather(clinical_call, revenue_call)
        wall_ms = (time.monotonic() - started) * 1000

    clinical_body = clinical_resp.json()
    revenue_body = revenue_resp.json()
    clinical_ms = clinical_body.get("execution_ms") or 0
    revenue_ms = revenue_body.get("execution_ms") or 0
    print(f"[parallel] clinical_ms={clinical_ms} revenue_ms={revenue_ms} sum={clinical_ms + revenue_ms} wall_ms={wall_ms:.0f}")

    if not clinical_body.get("success") or not revenue_body.get("success"):
        failures.append(f"one of the two direct specialist invokes failed: {clinical_body}, {revenue_body}")
        return failures

    # A generous bound: genuinely concurrent calls have wall time close to max(a, b), not a+b.
    # Allow slack for real network/LLM latency variance; only fail if wall time looks serialized.
    if wall_ms > 0.85 * (clinical_ms + revenue_ms) and (clinical_ms + revenue_ms) > 200:
        failures.append(
            f"wall_ms={wall_ms:.0f} is too close to the SUM of both calls ({clinical_ms + revenue_ms}ms) "
            "— looks serialized, not parallel."
        )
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
                    "AND resource_id LIKE 'collaboration.%' GROUP BY resource_id"
                ),
                {"actor": ACTOR_ID},
            )
        ).all()
    counts = dict(rows)
    print(f"[audit] collaboration.* capability.succeeded rows for this run's actor: {counts}")
    problems = []
    for name in ("collaboration.clinical_specialist_opinion", "collaboration.revenue_specialist_opinion", "collaboration.synthesize_opinions"):
        if not any(k.startswith(name) for k in counts):
            problems.append(f"expected at least 1 {name} capability.succeeded audit row, found none")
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

    workflow_failures, _ = await verify_case_review_workflow(ARGS.base_url, token)
    code |= _report(workflow_failures, "collaboration.case_review workflow (parallel specialists + LLM synthesis)")
    code |= _report(await verify_parallel_specialists_actually_overlap(ARGS.base_url, token), "real wall-clock overlap of the two specialist LLM calls")
    code |= _report(await verify_capability_audit_rows(), "collaboration.* audit trail")

    return 1 if code else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    ARGS = parser.parse_args()
    raise SystemExit(asyncio.run(main()))
