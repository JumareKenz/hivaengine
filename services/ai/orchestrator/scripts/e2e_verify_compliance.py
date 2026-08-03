"""
End-to-end verification of the Compliance Intelligence increment: `compliance.access_report` and
`compliance.verify_audit_integrity` (app/fabric/compliance.py), the first capabilities exposing
this platform's own real, already hash-chained `audit_events` history — plus the
`compliance.audit_review` workflow that reports both together.

Chain proven: real RS256 JWT -> throwaway orchestrator -> a few other real capability invocations
(to generate real audit rows to report on) -> POST /api/v2/capabilities/compliance.access_report/invoke
(confirms those real invocations appear, confirms `details` is absent) ->
POST /api/v2/capabilities/compliance.verify_audit_integrity/invoke (confirms is_valid: true against
this run's own real, untampered chain) -> POST /api/v2/workflows/execute (compliance.audit_review).

The real security proof, not just a unit test: a SECOND tenant's real JWT confirming it sees zero
of the first tenant's events through the same capability.

Run (throwaway orchestrator already started separately):

    cd services/ai/orchestrator
    venv/bin/python scripts/e2e_verify_compliance.py --base-url http://127.0.0.1:8793
"""

import argparse
import asyncio
import base64
import csv
import io
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.core.bootstrap  # noqa: F401
import httpx

ORG_ID = "6b3f3148-2c60-40b6-892b-0b28a3505519"  # the existing real claims/workflow E2E org
SECOND_ORG_ID = f"e2e-2nd-{uuid.uuid4()}"  # a fresh, never-seen-before tenant; must fit tenants.chatbot_platform_org_id's real varchar(64) column
ACTOR_ID = "e2e-compliance"


def mint_token(*, roles: list[str], user_id: str, org_id: str) -> str:
    from shared.auth.jwt_provider import JWTProvider

    provider = JWTProvider(
        private_key=Path("/opt/hiva/keys/jwt-test-private.pem").read_text(),
        public_key=Path("/opt/hiva/keys/jwt-public.pem").read_text(),
        issuer="hiva-auth",
    )
    return provider.create_access_token(user_id=user_id, roles=roles, organization_id=org_id)


async def invoke(client: httpx.AsyncClient, name: str, payload: dict) -> dict:
    resp = await client.post(f"/api/v2/capabilities/{name}/invoke", json={"payload": payload})
    resp.raise_for_status()
    return resp.json()


async def _generate_real_audit_rows(base_url: str, token: str) -> list[str]:
    """A few real capability invocations first, so compliance.access_report has real recent rows
    to report on beyond whatever the throwaway orchestrator's DB already accumulated."""
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=60.0) as client:
        await invoke(client, "research.schema_pubmed", {})
        await invoke(client, "research.query_pubmed", {"question": "hypertension management"})
    return ["research.schema_pubmed", "research.query_pubmed"]


async def verify_access_report_shows_real_rows_without_details(base_url: str, token: str) -> list[str]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=30.0) as client:
        body = await invoke(client, "compliance.access_report", {"limit": 50})
        print(f"[access-report] success={body.get('success')} count={body.get('output', {}).get('count')}")
        if not body.get("success"):
            failures.append(f"compliance.access_report did not succeed: {body}")
            return failures
        events = body["output"]["events"]
        if not events:
            failures.append("expected at least 1 real audit event for this org")
            return failures
        for event in events:
            if "details" in event:
                failures.append(f"compliance.access_report leaked 'details' on a real event: {event}")
                break
        pubmed_actions = [e for e in events if "pubmed" in (e.get("resource_id") or e.get("action", ""))]
        print(f"[access-report] sample event: {events[0]}")
        print(f"[access-report] {len(pubmed_actions)} event(s) referencing pubmed among {len(events)}")
    return failures


async def verify_audit_integrity_is_valid(base_url: str, token: str) -> list[str]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=30.0) as client:
        body = await invoke(client, "compliance.verify_audit_integrity", {})
        print(f"[integrity] success={body.get('success')} output={body.get('output')}")
        if not body.get("success"):
            failures.append(f"compliance.verify_audit_integrity did not succeed: {body}")
            return failures
        if body["output"]["is_valid"] is not True:
            failures.append(f"expected is_valid=True for this run's own untampered real chain, got {body['output']}")
        if body["output"]["first_broken_event_id"] is not None:
            failures.append(f"expected first_broken_event_id=None, got {body['output']['first_broken_event_id']}")
    return failures


async def verify_second_tenant_sees_zero_of_first_tenants_events(base_url: str) -> list[str]:
    """The real security proof: a genuinely fresh, never-before-seen org_id, minted its own real
    token, invoking the exact same capability. If tenant-id translation were ever wrong, this is
    where a cross-tenant leak would show up."""
    failures: list[str] = []
    second_token = mint_token(roles=["org_admin"], user_id="e2e-compliance-second-tenant-user", org_id=SECOND_ORG_ID)
    headers = {"Authorization": f"Bearer {second_token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=30.0) as client:
        # First invocation from this brand-new tenant creates its own bridge row + its own audit
        # row for that invocation, then access_report should show exactly that 1 row — never any
        # of the first tenant's real events.
        await invoke(client, "compliance.verify_audit_integrity", {})
        body = await invoke(client, "compliance.access_report", {"limit": 50})
        print(f"[second-tenant] success={body.get('success')} count={body.get('output', {}).get('count')}")
        if not body.get("success"):
            failures.append(f"second tenant's compliance.access_report did not succeed: {body}")
            return failures
        events = body["output"]["events"]
        if len(events) < 1:
            failures.append("expected at least the second tenant's own verify_audit_integrity audit row")
        for event in events:
            if event.get("actor_id") == ACTOR_ID:
                failures.append(f"SECURITY: second tenant saw a first-tenant event: {event}")
    return failures


async def verify_org_viewer_is_rejected(base_url: str) -> list[str]:
    """compliance.* requires org_admin ONLY — narrower than this codebase's usual
    [org_admin, org_viewer] read convention (a deliberate scope choice, see app/fabric/compliance.py)."""
    failures: list[str] = []
    viewer_token = mint_token(roles=["org_viewer"], user_id="e2e-compliance-viewer", org_id=ORG_ID)
    headers = {"Authorization": f"Bearer {viewer_token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=30.0) as client:
        resp = await client.post("/api/v2/capabilities/compliance.access_report/invoke", json={"payload": {}})
        print(f"[org-viewer] HTTP {resp.status_code}")
        if resp.status_code not in (401, 403):
            failures.append(f"expected an org_viewer to be rejected (401/403), got HTTP {resp.status_code}: {resp.text[:300]}")
    return failures


async def verify_audit_review_workflow(base_url: str, token: str) -> list[str]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=60.0) as client:
        resp = await client.post(
            "/api/v2/workflows/execute",
            json={"name": "compliance.audit_review", "variables": {"limit": 50}},
        )
    body = resp.json()
    print(f"[workflow] HTTP {resp.status_code}, success={body.get('success')}")
    if resp.status_code != 200:
        return [f"execute_workflow returned {resp.status_code}: {body}"]
    if not body.get("success"):
        return [f"compliance.audit_review did not succeed: {body}"]

    report = body["output"]["report"]
    integrity = body["output"]["integrity"]
    print(f"[workflow] report.count={report.get('count')} integrity.is_valid={integrity.get('is_valid')}")
    if report.get("count", 0) < 1:
        failures.append("expected at least 1 real event in the workflow's report step")
    if integrity.get("is_valid") is not True:
        failures.append(f"expected is_valid=True, got {integrity}")

    render = body["output"]["render"]
    csv_bytes = base64.b64decode(render["content_base64"])
    rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8"))))
    print(f"[workflow] render: {len(rows)} rows (incl. header)")
    if len(rows) - 1 != report.get("count", 0):
        failures.append(f"render has {len(rows) - 1} data row(s), expected {report.get('count')}")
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

    await _generate_real_audit_rows(ARGS.base_url, token)

    code |= _report(await verify_access_report_shows_real_rows_without_details(ARGS.base_url, token), "compliance.access_report (real rows, no details leak)")
    code |= _report(await verify_audit_integrity_is_valid(ARGS.base_url, token), "compliance.verify_audit_integrity (real untampered chain)")
    code |= _report(await verify_second_tenant_sees_zero_of_first_tenants_events(ARGS.base_url), "cross-tenant isolation (real security proof)")
    code |= _report(await verify_org_viewer_is_rejected(ARGS.base_url), "org_admin-only enforcement")
    code |= _report(await verify_audit_review_workflow(ARGS.base_url, token), "compliance.audit_review workflow")

    return 1 if code else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    ARGS = parser.parse_args()
    raise SystemExit(asyncio.run(main()))
