"""
End-to-end verification of the For-Each Fan-Out primitive (shared/fabric/composition/engine.py's
`ExecutionEngine._run_for_each_step`, `WorkflowStep.for_each`) — generalizes
`revenue_integrity.portfolio_report`'s own hand-rolled `asyncio.gather` loop into a real,
declarative Composition Engine step, proven against the new `revenue_integrity.portfolio_briefing`
registered workflow (app/fabric/workflows.py).

Chain proven: real RS256 JWT -> throwaway orchestrator -> POST /api/v2/workflows/execute with
`name="revenue_integrity.portfolio_briefing"` -> Planner (real CapabilityHost as
CapabilityIntrospector) -> ExecutionEngine's real for-each branch -> N real
`revenue_integrity.assess_claim` invocations (bounded concurrency) -> `reporting.render` consuming
the real aggregate via `$steps.assess_each.items` -> real, decodable CSV with one row per claim.
Also proves: real per-claim audit rows exist for the run's correlation id (the fan-out genuinely
went through governed CapabilityHost.invoke() calls, not a bypass), and a deliberately-oversized
claim_ids list fails that one step cleanly (HTTP 200, WorkflowResult.success=False) rather than
raising or crashing the request.

Fixture: only one known-good real claim id (CLM0657298413) exists in this dev environment —
follows the exact same precedent `capabilities/hiva_revenue_integrity/scripts/e2e_verify.py`
already established for `revenue_integrity.portfolio_report`: repeat it twice so the fan-out path
is exercised with real data even without a second distinct claim id.

Run (throwaway orchestrator already started separately, per this service's own README):

    openssl rsa -in /opt/hiva/keys/jwt-test-private.pem -pubout -out /tmp/jwt-test-public.pem
    JWT_PUBLIC_KEY_PATH=/tmp/jwt-test-public.pem \
        venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8790

    cd services/ai/orchestrator
    venv/bin/python scripts/e2e_verify_for_each_fan_out.py --base-url http://127.0.0.1:8790 \
        --claim-id CLM0657298413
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

from shared.fabric.composition.engine import MAX_FOR_EACH_ITEMS

ORG_ID = "6b3f3148-2c60-40b6-892b-0b28a3505519"  # the existing real claims/workflow E2E org
ACTOR_ID = "e2e-for-each-fan-out"


def mint_token(*, roles: list[str], user_id: str) -> str:
    from shared.auth.jwt_provider import JWTProvider

    provider = JWTProvider(
        private_key=Path("/opt/hiva/keys/jwt-test-private.pem").read_text(),
        public_key=Path("/opt/hiva/keys/jwt-public.pem").read_text(),
        issuer="hiva-auth",
    )
    return provider.create_access_token(user_id=user_id, roles=roles, organization_id=ORG_ID)


async def verify_portfolio_briefing(base_url: str, token: str, claim_id: str) -> tuple[list[str], str | None]:
    failures: list[str] = []
    claim_ids = [claim_id, claim_id]
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, timeout=300.0, headers=headers) as client:
        resp = await client.post(
            "/api/v2/workflows/execute",
            json={"name": "revenue_integrity.portfolio_briefing", "variables": {"claim_ids": claim_ids}},
        )
    body = resp.json()
    print(f"[briefing] HTTP {resp.status_code}, success={body.get('success')}")
    if resp.status_code != 200:
        return [f"execute_workflow returned {resp.status_code}: {body}"], None

    correlation_id = body.get("correlation_id")
    if not body.get("success"):
        return [f"portfolio_briefing did not succeed: {body}"], correlation_id

    assess_output = body["output"]["assess_each"]
    print(
        f"[briefing] items_evaluated={assess_output['items_evaluated']} "
        f"items_failed={assess_output['items_failed']}"
    )
    if assess_output["items_evaluated"] != len(claim_ids):
        failures.append(f"items_evaluated={assess_output['items_evaluated']} != {len(claim_ids)} claim_ids given")
    if assess_output["items_failed"] != 0:
        failures.append(f"expected 0 failed items for a known-good claim id, got {assess_output['items_failed']}")

    rows = assess_output["items"]
    print(f"[briefing] rows: {[(r['item'], r['error']) for r in rows]}")
    if [r["item"] for r in rows] != claim_ids:
        failures.append(f"row order/values don't match claim_ids: {[r['item'] for r in rows]} != {claim_ids}")
    for row in rows:
        if not row["output"] or row["output"].get("claim_id") != claim_id:
            failures.append(f"row for {row['item']!r} has no real revenue_integrity.assess_claim output: {row}")

    report_output = body["output"]["report"]
    csv_bytes = base64.b64decode(report_output["content_base64"])
    csv_rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8"))))
    print(f"[briefing] decoded CSV: {len(csv_rows)} rows (incl. header): {csv_rows[0]}")
    if len(csv_rows) - 1 != len(claim_ids):
        failures.append(f"CSV has {len(csv_rows) - 1} data row(s), expected {len(claim_ids)}")

    return failures, correlation_id


async def verify_audit_rows_for_the_fan_out(correlation_id: str | None) -> list[str]:
    """Proves the fan-out genuinely went through governed CapabilityHost.invoke() calls — real
    capability.succeeded audit rows for this run's actor, one per claim, same audit-trail proof
    pattern every other live-infra script in this session already uses."""
    if correlation_id is None:
        return ["no correlation_id returned — cannot check audit rows"]
    from app.core.database import async_session
    from sqlalchemy import text

    async with async_session() as session:
        # correlation_id is folded into `details` (JSONB), not its own column — see
        # app/fabric/adapters.py::PostgresAuditSink.record()'s own docstring for why.
        rows = (
            await session.execute(
                text(
                    "SELECT resource_id, count(*) FROM audit_events "
                    "WHERE action = 'capability.succeeded' AND actor_id = :actor "
                    "AND details->>'correlation_id' = :correlation_id "
                    "AND resource_id LIKE 'revenue_integrity.assess_claim%' "
                    "GROUP BY resource_id"
                ),
                {"actor": ACTOR_ID, "correlation_id": correlation_id},
            )
        ).all()
    counts = dict(rows)
    print(f"[audit] revenue_integrity.assess_claim capability.succeeded rows for correlation_id={correlation_id}: {counts}")
    total = sum(counts.values())
    if total < 2:
        return [f"expected at least 2 capability.succeeded audit rows for the fan-out (one per claim), found {total}"]
    return []


async def verify_oversized_list_fails_cleanly(base_url: str, token: str, claim_id: str) -> list[str]:
    failures: list[str] = []
    too_many = [claim_id] * (MAX_FOR_EACH_ITEMS + 1)
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, timeout=300.0, headers=headers) as client:
        resp = await client.post(
            "/api/v2/workflows/execute",
            json={"name": "revenue_integrity.portfolio_briefing", "variables": {"claim_ids": too_many}},
        )
    print(f"[oversized] HTTP {resp.status_code} for {len(too_many)} claim_ids (max is {MAX_FOR_EACH_ITEMS})")
    if resp.status_code != 200:
        failures.append(f"expected a clean HTTP 200 WorkflowResult (not a raised error), got {resp.status_code}: {resp.text}")
        return failures
    body = resp.json()
    if body.get("success"):
        failures.append(f"expected success=False for an oversized claim_ids list, got: {body}")
    error = (body.get("evidence") or {}).get("assess_each", {}).get("error", "")
    print(f"[oversized] assess_each evidence error: {error!r}")
    if "exceeding the max" not in error:
        failures.append(f"expected assess_each's evidence.error to mention the max-items bound, got {error!r}")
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

    briefing_failures, correlation_id = await verify_portfolio_briefing(ARGS.base_url, token, ARGS.claim_id)
    code |= _report(briefing_failures, "portfolio_briefing (for-each fan-out) against real claims")

    code |= _report(await verify_audit_rows_for_the_fan_out(correlation_id), "fan-out audit trail")

    code |= _report(await verify_oversized_list_fails_cleanly(ARGS.base_url, token, ARGS.claim_id), "oversized claim_ids list fails cleanly")

    return 1 if code else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--claim-id", required=True)
    ARGS = parser.parse_args()
    raise SystemExit(asyncio.run(main()))
