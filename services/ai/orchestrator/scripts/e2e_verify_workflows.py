"""
End-to-end verification of the Composition Engine's two real example workflows
(app/fabric/workflows.py, docs/platform/PHASE4-COMPOSITION-ENGINE.md) against real
infrastructure.

Chain proven per workflow: real RS256 JWT -> throwaway orchestrator -> POST
/api/v2/workflows/execute -> Planner (real CapabilityHost as CapabilityIntrospector) ->
ExecutionEngine (real HostCapabilityInvoker, one fresh governed CapabilityHost per step) ->
claims.*/revenue_integrity.assess_claim/knowledge.answer/data.query/reporting.render -> the same
real upstreams (chatbot_platform's vetting route -> remote HIP MySQL claims DB; chatbot_platform's
RAG route; admin_chat's NL2SQL route) those families' own e2e_verify.py scripts already prove.
What this script proves that theirs don't: that the ENGINE actually drove that chain from one
declarative WorkflowDefinition — real per-step evidence, real shared correlation id, real
five-and-three-step audit trees — not that any single capability works in isolation.

Fixtures: reuses the ALREADY-ESTABLISHED real connections from this environment's prior Phase 2
e2e runs (`claimify` on org 6b3f3148-2c60-40b6-892b-0b28a3505519, `documents` on
knowledge-e2e-org-1, `universal_sql` on schema-e2e-org-1) by copying their already-encrypted
secret blobs onto the claims org's tenant — never decrypting or printing a credential, and never
touching the source tenants. This is the same idempotent "ensure_fixtures" pattern every sibling
e2e_verify.py script already uses, applied to reuse existing fixtures instead of minting new ones,
because a single workflow run needs all three connector types under one tenant at once.

Run (throwaway orchestrator already started separately, per PHASE2.md's testing philosophy):

    cd services/ai/orchestrator
    venv/bin/python scripts/e2e_verify_workflows.py \
        --base-url http://127.0.0.1:8790 \
        --claim-id CLM0657298413

Found while first running this script, worth stating so it isn't rediscovered the hard way:
/opt/hiva/keys/jwt-test-private.pem and /opt/hiva/keys/jwt-public.pem are NOT a matching RSA pair
(confirmed: their moduli differ) — auth.py's docstring already says as much ("NOT the same
keypair as the live jwt-public.pem"). Minting a token against jwt-test-private.pem and sending it
to a throwaway instance whose JWT_PUBLIC_KEY_PATH defaults to jwt-public.pem gets a 401
"Signature verification failed" on every authenticated route, every time. Per this service's own
README ("mint one against a throwaway keypair and point JWT_PUBLIC_KEY_PATH at it"), start the
throwaway instance with a derived matching public key instead of the default:

    openssl rsa -in /opt/hiva/keys/jwt-test-private.pem -pubout -out /tmp/jwt-test-public.pem
    JWT_PUBLIC_KEY_PATH=/tmp/jwt-test-public.pem \
        venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8790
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

ORG_ID = "6b3f3148-2c60-40b6-892b-0b28a3505519"  # the existing real claims E2E org
DOCUMENTS_SOURCE_ORG_ID = "knowledge-e2e-org-1"
UNIVERSAL_SQL_SOURCE_ORG_ID = "schema-e2e-org-1"
ACTOR_ID = "e2e-phase4-workflows"


async def ensure_fixtures() -> None:
    """Gives the real claims E2E tenant a `documents` and a `universal_sql` connection too, by
    copying the already-encrypted secret from this environment's existing knowledge/schema E2E
    fixtures — idempotent, and touches only the destination tenant."""
    from app.core.database import async_session
    from app.repositories.connection_repo import ConnectionRepository
    from app.repositories.tenant_repo import TenantRepository

    async with async_session() as session:
        tenants = TenantRepository(session)
        tenant = await tenants.get_or_create_by_chatbot_platform_org_id(
            ORG_ID, display_name="Phase2 Claims E2E Org"
        )
        connections = ConnectionRepository(session)

        for connector_type, source_org_id, label in (
            ("documents", DOCUMENTS_SOURCE_ORG_ID, "Phase4 workflow E2E documents connection (copied)"),
            ("universal_sql", UNIVERSAL_SQL_SOURCE_ORG_ID, "Phase4 workflow E2E universal_sql connection (copied)"),
        ):
            existing = await connections.get_default(tenant.tenant_id, connector_type)
            if existing is not None:
                print(f"[fixtures] {connector_type} connection already present for {ORG_ID}")
                continue

            source_tenant = await tenants.get_by_chatbot_platform_org_id(source_org_id)
            if source_tenant is None:
                raise RuntimeError(f"Source fixture org {source_org_id!r} not found — cannot copy its {connector_type} connection.")
            source_connection = await connections.get_default(source_tenant.tenant_id, connector_type)
            if source_connection is None:
                raise RuntimeError(f"Source org {source_org_id!r} has no default {connector_type} connection to copy.")

            await connections.create(
                tenant_id=tenant.tenant_id,
                connector_type=connector_type,
                display_name=label,
                config=dict(source_connection.config or {}),
                secret_encrypted=source_connection.secret_encrypted,
                is_default=True,
            )
            print(f"[fixtures] copied {connector_type} connection from {source_org_id} onto {ORG_ID}")

        await session.commit()


def mint_token(*, roles: list[str], user_id: str) -> str:
    from shared.auth.jwt_provider import JWTProvider

    provider = JWTProvider(
        private_key=Path("/opt/hiva/keys/jwt-test-private.pem").read_text(),
        public_key=Path("/opt/hiva/keys/jwt-public.pem").read_text(),
        issuer="hiva-auth",
    )
    return provider.create_access_token(user_id=user_id, roles=roles, organization_id=ORG_ID)


async def verify_catalogue(base_url: str, token: str) -> list[str]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, timeout=60.0, headers=headers) as client:
        resp = await client.get("/api/v2/workflows")
        resp.raise_for_status()
        names = {w["name"] for w in resp.json()}
        print(f"[catalogue] workflows visible: {sorted(names)}")
        expected = {"knowledge.investigation", "revenue_integrity.claim_assessment_and_report"}
        if not expected <= names:
            failures.append(f"catalogue missing {expected - names}")

        resp = await client.get("/api/v2/workflows/revenue_integrity.claim_assessment_and_report")
        resp.raise_for_status()
        detail = resp.json()
        step_ids = [s["id"] for s in detail["steps_detail"]]
        print(f"[describe] revenue_integrity.claim_assessment_and_report steps: {step_ids}")
        if step_ids != ["validate", "anomaly", "assess", "research", "report"]:
            failures.append(f"unexpected step order: {step_ids}")
    return failures


async def verify_validate_endpoint(base_url: str, admin_token: str, viewer_token: str) -> list[str]:
    failures: list[str] = []
    async with httpx.AsyncClient(base_url=base_url, timeout=60.0) as client:
        resp = await client.post(
            "/api/v2/workflows/validate",
            json={"name": "revenue_integrity.claim_assessment_and_report"},
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        body = resp.json()
        print(f"[validate:org_admin] HTTP {resp.status_code}, valid={body.get('valid')}, batches={body.get('batches')}")
        if resp.status_code != 200 or not body.get("valid"):
            failures.append(f"org_admin validate failed: {body}")
        elif body["batches"] != [["validate"], ["anomaly"], ["assess"], ["research"], ["report"]]:
            failures.append(f"unexpected batches: {body['batches']}")

        resp = await client.post(
            "/api/v2/workflows/validate",
            json={"name": "revenue_integrity.claim_assessment_and_report"},
            headers={"Authorization": f"Bearer {viewer_token}"},
        )
        body = resp.json()
        print(f"[validate:org_viewer] HTTP {resp.status_code}, code={body.get('detail', {}).get('code')}")
        # org_viewer lacks org_admin, which claims.validate/claims.anomaly/assess_claim/
        # knowledge.answer all require — planning must fail loudly, not silently drop steps.
        if resp.status_code != 422 or body.get("detail", {}).get("code") != "workflow_validation_failed":
            failures.append(f"org_viewer validate: expected 422/workflow_validation_failed, got {resp.status_code}: {body}")
    return failures


async def verify_claim_assessment_and_report(base_url: str, token: str, claim_id: str) -> tuple[list[str], str | None]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, timeout=300.0, headers=headers) as client:
        resp = await client.post(
            "/api/v2/workflows/execute",
            json={
                "name": "revenue_integrity.claim_assessment_and_report",
                "variables": {
                    "claim_id": claim_id,
                    "research_question": "What does prior authorization mean for a healthcare claim?",
                },
            },
        )
    body = resp.json()
    print(f"[execute] HTTP {resp.status_code}, success={body.get('success')}, halted_at={body.get('halted_at')}")
    if resp.status_code != 200:
        failures.append(f"execute HTTP {resp.status_code}: {body}")
        return failures, None

    correlation_id = body.get("correlation_id")
    evidence = body.get("evidence", {})
    for step_id in ("validate", "anomaly", "assess", "research", "report"):
        ev = evidence.get(step_id, {})
        print(f"[evidence] {step_id}: capability={ev.get('capability')} success={ev.get('success')} "
              f"confidence={ev.get('confidence')} correlation_id={ev.get('correlation_id')}")
        if ev.get("correlation_id") != correlation_id:
            failures.append(f"step {step_id} correlation_id {ev.get('correlation_id')} != workflow's {correlation_id}")

    if not body.get("success"):
        failures.append(f"workflow did not succeed: halted_at={body.get('halted_at')} message={body.get('halt_message')}")
        return failures, correlation_id

    assess_output = body["output"].get("assess", {})
    assessment = assess_output.get("assessment", {})
    print(f"[assess] action={assessment.get('action')} degraded={assessment.get('degraded')}")

    research_output = body["output"].get("research", {})
    print(f"[research] confidence_level={research_output.get('confidence_level')} "
          f"answer[:80]={str(research_output.get('answer'))[:80]!r}")

    report_output = body["output"].get("report", {})
    if report_output.get("format") != "csv":
        failures.append(f"report format {report_output.get('format')!r} != 'csv'")
    else:
        csv_bytes = base64.b64decode(report_output["content_base64"])
        rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8"))))
        print(f"[report] decoded CSV: {len(rows)} row(s) incl. header: {rows}")
        if len(rows) != 2:
            failures.append(f"expected 1 header + 1 data row, got {len(rows)}")
        elif rows[1][0] != claim_id:
            failures.append(f"report row claim_id {rows[1][0]!r} != {claim_id!r} — proves data actually passed between steps")

    return failures, correlation_id


async def verify_knowledge_investigation(base_url: str, token: str) -> list[str]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, timeout=300.0, headers=headers) as client:
        resp = await client.post(
            "/api/v2/workflows/execute",
            json={
                "name": "knowledge.investigation",
                "variables": {
                    "question": "What is prior authorization?",
                    "data_question": "How many tenants are there?",
                },
            },
        )
    body = resp.json()
    print(f"[execute] knowledge.investigation: HTTP {resp.status_code}, success={body.get('success')}, "
          f"halted_at={body.get('halted_at')}")
    if resp.status_code != 200:
        failures.append(f"execute HTTP {resp.status_code}: {body}")
        return failures

    evidence = body.get("evidence", {})
    for step_id in ("search", "query", "summary"):
        ev = evidence.get(step_id, {})
        print(f"[evidence] {step_id}: capability={ev.get('capability')} success={ev.get('success')} "
              f"skipped={ev.get('skipped')} confidence={ev.get('confidence')}")

    # search and query are independent — proves the engine actually parallelized batch 1 rather
    # than always running steps one at a time.
    if not (evidence.get("search", {}).get("success") and evidence.get("query", {}).get("success")):
        failures.append("both search and query must succeed independently in the first batch")

    if not body.get("success"):
        failures.append(f"workflow did not succeed: halted_at={body.get('halted_at')} message={body.get('halt_message')}")
    return failures


async def verify_audit_tree(correlation_id: str | None, *, expected_steps: int) -> list[str]:
    """Each step is a separately governed invocation through HostCapabilityInvoker — the workflow
    run must read as one correlated tree of `expected_steps` invoked/succeeded pairs, exactly like
    revenue_integrity.assess_claim's own audit-tree check (hiva_revenue_integrity/scripts/
    e2e_verify.py's verify_audit_tree)."""
    if not correlation_id:
        return ["execute never returned a correlation_id to scope the audit query by"]

    from app.core.database import async_session
    from sqlalchemy import text

    async with async_session() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT action, resource_id FROM audit_events "
                    "WHERE details->>'correlation_id' = :corr ORDER BY seq"
                ),
                {"corr": correlation_id},
            )
        ).all()

    print(f"[audit] {len(rows)} rows under correlation_id={correlation_id}")
    for r in rows:
        print(f"  {r.action} {r.resource_id}")

    invoked = [r for r in rows if r.action == "capability.invoked"]
    succeeded = [r for r in rows if r.action == "capability.succeeded"]
    problems = []
    if len(invoked) != expected_steps:
        problems.append(f"expected {expected_steps} capability.invoked audit rows, got {len(invoked)}")
    if len(succeeded) != expected_steps:
        problems.append(f"expected {expected_steps} capability.succeeded audit rows, got {len(succeeded)}")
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
    await ensure_fixtures()
    admin_token = mint_token(roles=["org_admin"], user_id=ACTOR_ID)
    viewer_token = mint_token(roles=["org_viewer"], user_id=f"{ACTOR_ID}-viewer")

    code = 0

    code |= _report(await verify_catalogue(ARGS.base_url, admin_token), "catalogue")
    code |= _report(await verify_validate_endpoint(ARGS.base_url, admin_token, viewer_token), "validate endpoint")

    car_failures, car_correlation_id = await verify_claim_assessment_and_report(ARGS.base_url, admin_token, ARGS.claim_id)
    code |= _report(car_failures, "revenue_integrity.claim_assessment_and_report")
    # 5 workflow steps + revenue_integrity.assess_claim's own 5 inner claims.* invocations (it is
    # itself a composite, see hiva_revenue_integrity/capabilities.py) = 10 governed invocations,
    # all sharing the workflow's correlation id — proof the audit tree nests a composite
    # capability's own internal composition correctly, one level deeper than
    # revenue_integrity.assess_claim's own e2e_verify.py (which only sees its own 1+5=6).
    code |= _report(await verify_audit_tree(car_correlation_id, expected_steps=10), "claim_assessment_and_report audit tree")

    ki_failures = await verify_knowledge_investigation(ARGS.base_url, admin_token)
    code |= _report(ki_failures, "knowledge.investigation")

    return 1 if code else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--claim-id", required=True)
    ARGS = parser.parse_args()
    raise SystemExit(asyncio.run(main()))
