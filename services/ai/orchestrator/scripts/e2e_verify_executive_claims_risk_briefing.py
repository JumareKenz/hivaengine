"""
End-to-end verification of the Executive Copilot increment (v1: the claim-discovery route +
autonomous workflow; Claims Risk Synthesis: the `prioritize` step joining both fan-outs into one
ranked list). The new claim-discovery route (chatbot_platform's GET /api/v1/vetting/claims, backed
by the `organizations.hip_agency_id` mapping) and the `claims.list_recent` capability
(hiva_claims_intelligence), composed with the For-Each Fan-Out primitive and the new
`executive.prioritize_claims_risk` capability (app/fabric/executive.py) into the autonomous
`executive.claims_risk_briefing` workflow (app/fabric/workflows.py).

Chain proven: real RS256 JWT -> throwaway orchestrator -> POST /api/v2/workflows/execute with
name="executive.claims_risk_briefing" -> Planner -> ExecutionEngine's `discover` step ->
claims.list_recent -> real HTTP call to a throwaway chatbot_platform instance -> real GET
/vetting/claims -> real HIP MySQL query scoped by the E2E org's hip_agency_id=90 -> real claim
rows (no caller-supplied claim_ids anywhere in this chain) -> two concurrent for_each fan-outs
(assess_each via revenue_integrity.assess_claim, anomaly_each via claims.anomaly) over the
discovered claims -> `prioritize` (executive.prioritize_claims_risk, pure computation, no
upstream) joins both aggregates by claim_id -> one real, decodable, descending-ranked CSV report.

Also proves: an org with no hip_agency_id fails the `discover` step cleanly (no exception escaping
the request, same "halted run is data, not a raised error" posture as every other engine failure
mode this session has proven).

Fixture note: org 6b3f3148-2c60-40b6-892b-0b28a3505519 ("Phase2 Claims E2E Org", this session's
standing claims/workflow E2E fixture) had hip_agency_id=90 set directly against chatbot_platform's
real Postgres DB for this verification — the same real agency claim CLM0657298413 (used by every
other E2E script this session) belongs to, confirmed via a direct HIP MySQL query before this
script was written.

Run (throwaway chatbot_platform + throwaway orchestrator already started separately):

    # chatbot_platform (real Postgres + real HIP MySQL, new code):
    cd services/ai/chatbot_platform && venv/bin/uvicorn main:app --host 127.0.0.1 --port 8490

    # orchestrator, pointed at the throwaway chatbot_platform:
    openssl rsa -in /opt/hiva/keys/jwt-test-private.pem -pubout -out /tmp/jwt-test-public.pem
    cd services/ai/orchestrator
    JWT_PUBLIC_KEY_PATH=/tmp/jwt-test-public.pem CHATBOT_PLATFORM_BASE_URL=http://127.0.0.1:8490 \
        venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8790

    venv/bin/python scripts/e2e_verify_executive_claims_risk_briefing.py --base-url http://127.0.0.1:8790
"""

import argparse
import asyncio
import base64
import csv
import io
import itertools
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.core.bootstrap  # noqa: F401
import httpx

ORG_ID = "6b3f3148-2c60-40b6-892b-0b28a3505519"  # the existing real claims/workflow E2E org
ACTOR_ID = "e2e-executive-claims-risk-briefing"

# Only one org in this dev environment has a working `claimify` credential (the one this whole
# session's claims/revenue_integrity E2E scripts already depend on) — so the "unmapped org" case
# reuses ORG_ID itself, toggling chatbot_platform's real hip_agency_id column around the check,
# rather than needing a second org with its own claimify connection that doesn't exist here.
CHATBOT_PLATFORM_DATABASE_URL = "postgresql://hiva:hiva_secret@localhost:5432/chatbot_platform"


def mint_token(*, roles: list[str], user_id: str, org_id: str) -> str:
    from shared.auth.jwt_provider import JWTProvider

    provider = JWTProvider(
        private_key=Path("/opt/hiva/keys/jwt-test-private.pem").read_text(),
        public_key=Path("/opt/hiva/keys/jwt-public.pem").read_text(),
        issuer="hiva-auth",
    )
    return provider.create_access_token(user_id=user_id, roles=roles, organization_id=org_id)


async def verify_autonomous_briefing(base_url: str, token: str) -> tuple[list[str], dict | None]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, timeout=300.0, headers=headers) as client:
        resp = await client.post(
            "/api/v2/workflows/execute",
            json={
                "name": "executive.claims_risk_briefing",
                "variables": {"since": "2026-07-01T00:00:00Z", "limit": 10},
            },
        )
    body = resp.json()
    print(f"[briefing] HTTP {resp.status_code}, success={body.get('success')}")
    if resp.status_code != 200:
        return [f"execute_workflow returned {resp.status_code}: {body}"], None
    if not body.get("success"):
        return [f"executive.claims_risk_briefing did not succeed: {body}"], body

    discover = body["output"]["discover"]
    print(f"[briefing] discover.count={discover['count']} claims={[c['claim_id'] for c in discover['claims']]}")
    if discover["count"] == 0:
        failures.append("discover found 0 claims — cannot prove autonomous fan-out with no items")
    # Not asserting CLM0657298413 specifically appears: agency 90 is a genuinely busy real
    # agency (94,736 claims, several created today) — `since=2026-07-01, limit=10` returns the
    # 10 MOST RECENT, so that one 2026-07-31 fixture claim can legitimately age out of the top
    # 10. Discovering *some* real, non-empty, correctly-ordered set is the actual thing being
    # proven here, not the presence of one specific fixture id.
    claim_ids = [c["claim_id"] for c in discover["claims"]]
    if len(set(claim_ids)) != len(claim_ids):
        failures.append(f"discover returned duplicate claim_ids: {claim_ids}")
    created_ats = [c["created_at"] for c in discover["claims"]]
    if created_ats != sorted(created_ats, reverse=True):
        failures.append(f"discover's claims are not ordered most-recent-first: {created_ats}")

    n = discover["count"]
    for step_id in ("assess_each", "anomaly_each"):
        step_out = body["output"][step_id]
        print(f"[briefing] {step_id}: items_evaluated={step_out['items_evaluated']} items_failed={step_out['items_failed']}")
        if step_out["items_evaluated"] != n:
            failures.append(f"{step_id}.items_evaluated={step_out['items_evaluated']} != discover.count={n}")

    ranked = body["output"]["prioritize"]["ranked_claims"]
    print(f"[briefing] prioritize: {len(ranked)} ranked claims")
    if len(ranked) != n:
        failures.append(f"prioritize.ranked_claims has {len(ranked)} rows, expected {n} (discover.count)")

    scores = [row["priority_score"] for row in ranked]
    if scores != sorted(scores, reverse=True):
        failures.append(f"ranked_claims is not sorted descending by priority_score: {scores}")
    claim_ids_in_order = [row["claim_id"] for row in ranked]
    if claim_ids_in_order != sorted(claim_ids_in_order):
        # only a hard requirement within a tied score-group — check that explicitly instead of
        # assuming globally sorted claim_ids, since distinct scores may not sort alphabetically.
        for score, group in itertools.groupby(ranked, key=lambda r: r["priority_score"]):
            ids = [r["claim_id"] for r in group]
            if ids != sorted(ids):
                failures.append(f"tie-break by claim_id violated within score={score}: {ids}")

    # Independent re-derivation of the documented scoring policy (app/fabric/executive.py's
    # ACTION_WEIGHT/ANOMALY_*_WEIGHT constants) against the REAL response, not a fixture — proves
    # the live system actually applied the policy it documents, regardless of which specific
    # actions/anomaly counts this batch of real claims happens to contain today.
    ACTION_WEIGHT = {"REJECT": 100.0, "RECOVER_OVERBILLING": 75.0, "REVIEW": 40.0, "APPROVE": 0.0}
    for row in ranked:
        if row["revenue_error"]:
            expected = 40.0  # REVENUE_ERROR_WEIGHT
        else:
            expected = ACTION_WEIGHT.get(row["revenue_action"], 40.0)
        if row["anomaly_error"]:
            expected += 20.0  # ANOMALY_ERROR_WEIGHT
        else:
            expected += min(row["anomaly_count"] * 10.0, 50.0)
            expected += (row["max_price_variance_pct"] or 0.0) * 0.2
        if abs(row["priority_score"] - expected) > 1e-9:
            failures.append(
                f"{row['claim_id']}: priority_score={row['priority_score']} does not match "
                f"the documented policy re-derived independently ({expected}): {row}"
            )
    print(f"[briefing] independently re-derived scores match for all {len(ranked)} claims" if not any(
        "does not match the documented policy" in f for f in failures
    ) else "[briefing] score mismatch found — see failures")

    report = body["output"]["report"]
    csv_bytes = base64.b64decode(report["content_base64"])
    rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8"))))
    print(f"[briefing] report: {len(rows)} rows (incl. header): {rows[0]}")
    if len(rows) - 1 != n:
        failures.append(f"report has {len(rows) - 1} data row(s), expected {n}")

    return failures, body


async def _set_hip_agency_id(value: int | None) -> None:
    import asyncpg

    conn = await asyncpg.connect(CHATBOT_PLATFORM_DATABASE_URL)
    try:
        await conn.execute(
            "UPDATE organizations SET hip_agency_id = $1 WHERE id = $2", value, ORG_ID
        )
    finally:
        await conn.close()


async def verify_unmapped_org_fails_cleanly(base_url: str, token: str) -> list[str]:
    """An org with no hip_agency_id must fail the `discover` step cleanly (data, not a raised
    error) — same posture as the oversized-list case the For-Each Fan-Out increment proved.
    Reuses ORG_ID (the only org here with a working claimify credential), toggling
    hip_agency_id off then back on around the check so the positive test above is unaffected."""
    failures: list[str] = []
    await _set_hip_agency_id(None)
    try:
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(base_url=base_url, timeout=300.0, headers=headers) as client:
            resp = await client.post(
                "/api/v2/workflows/execute",
                json={
                    "name": "executive.claims_risk_briefing",
                    "variables": {"since": "2026-07-01T00:00:00Z", "limit": 10},
                },
            )
    finally:
        await _set_hip_agency_id(90)

    print(f"[unmapped-org] HTTP {resp.status_code}")
    if resp.status_code != 200:
        failures.append(f"expected a clean HTTP 200 WorkflowResult (not a raised error), got {resp.status_code}: {resp.text}")
        return failures
    body = resp.json()
    if body.get("success"):
        failures.append(f"expected success=False for an org with no hip_agency_id, got: {body}")
    error = (body.get("evidence") or {}).get("discover", {}).get("error", "")
    print(f"[unmapped-org] discover evidence error: {error!r}")
    if "HIP agency" not in error:
        failures.append(f"expected discover's evidence.error to mention the missing HIP agency link, got {error!r}")
    return failures


async def verify_no_variables_supplied_uses_real_defaults(base_url: str, token: str) -> list[str]:
    """The Claims Risk Synthesis follow-on ("teach the LLM planner about this workflow") found
    that a conversational caller has no reason to ever mention `limit` — a real Pydantic check
    proved `ListRecentInput.model_validate({"since": None, "limit": None})` hard-crashes, because
    `since`/`limit` are this codebase's first workflow variables mapping to a capability field
    with its own server-side default (`limit: int = Field(default=20, ...)`). Fixed at the engine
    level (shared/fabric/composition/engine.py's `_substitute`/`_resolve_placeholder`): an
    unsupplied `$var.` reference is now OMITTED from the built payload, not passed as a literal
    `None`, so the capability's own default actually applies. `variables={}` here is exactly the
    payload an LLM selection with no reason to mention since/limit would produce."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, timeout=300.0, headers=headers) as client:
        resp = await client.post(
            "/api/v2/workflows/execute",
            json={"name": "executive.claims_risk_briefing", "variables": {}},
        )
    print(f"[no-vars] HTTP {resp.status_code}, success={resp.json().get('success') if resp.status_code == 200 else None}")
    if resp.status_code != 200:
        failures.append(f"expected a clean HTTP 200 (not a raised validation error), got {resp.status_code}: {resp.text}")
        return failures
    body = resp.json()
    if not body.get("success"):
        failures.append(f"expected success=True with no variables supplied (server defaults should apply), got: {body}")
        return failures
    discover = body["output"]["discover"]
    print(f"[no-vars] discover.count={discover['count']} (server default: last 24h, limit 20)")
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
    token = mint_token(roles=["org_admin"], user_id=ACTOR_ID, org_id=ORG_ID)
    code = 0

    briefing_failures, _ = await verify_autonomous_briefing(ARGS.base_url, token)
    code |= _report(briefing_failures, "executive.claims_risk_briefing (autonomous discovery + dual fan-out)")

    code |= _report(await verify_unmapped_org_fails_cleanly(ARGS.base_url, token), "unmapped org fails discover cleanly")

    code |= _report(
        await verify_no_variables_supplied_uses_real_defaults(ARGS.base_url, token),
        "no variables supplied (conversational-caller shape) uses real server defaults",
    )

    return 1 if code else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    ARGS = parser.parse_args()
    raise SystemExit(asyncio.run(main()))
