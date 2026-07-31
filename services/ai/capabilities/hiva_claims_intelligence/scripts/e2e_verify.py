"""
End-to-end verification of the claims.* family against real infrastructure.

Chain proven: real RS256 JWT → throwaway orchestrator (real FastAPI app, real Postgres audit
chain, real capability host) → hiva-claims-intelligence → chatbot_platform's live vetting route
(real org API key) → the remote HIP MySQL production-schema claims database.

Run from the orchestrator directory with its venv (so .env and bootstrap apply):

    cd services/ai/orchestrator
    venv/bin/python ../capabilities/hiva_claims_intelligence/scripts/e2e_verify.py \
        --base-url http://127.0.0.1:8790 \
        --org-id <chatbot_platform org uuid> \
        --api-key <cp_... raw org API key> \
        --claim-id <claim_unique_id present in the HIP DB>

Fixture setup (tenant row + encrypted claimify connection) is idempotent and uses the
orchestrator's own repositories and Fernet crypto — the same code paths the app uses, not a
parallel implementation. Never restarts or touches the live services; expects a *throwaway*
orchestrator instance started by the caller (see PHASE2.md testing philosophy).
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "orchestrator"))

import app.core.bootstrap  # noqa: F401  (puts services/ai on sys.path)
import httpx

CAPABILITIES = [
    "claims.validate",
    "claims.price_integrity",
    "claims.eligibility",
    "claims.drug_safety",
    "claims.anomaly",
    "claims.quality_score",
    "claims.financial_impact",
]


async def ensure_fixtures(org_id: str, api_key: str) -> None:
    from app.core.crypto import get_connection_crypto
    from app.core.database import async_session
    from app.repositories.connection_repo import ConnectionRepository
    from app.repositories.tenant_repo import TenantRepository

    async with async_session() as session:
        tenants = TenantRepository(session)
        tenant = await tenants.get_or_create_by_chatbot_platform_org_id(
            org_id, display_name="Phase2 Claims E2E Org"
        )
        connections = ConnectionRepository(session)
        existing = await connections.get_default(tenant.tenant_id, "claimify")
        if existing is None:
            await connections.create(
                tenant_id=tenant.tenant_id,
                connector_type="claimify",
                display_name="Phase2 claims E2E claimify credential",
                config={},
                secret_encrypted=get_connection_crypto().encrypt(api_key),
                is_default=True,
            )
        await session.commit()
    print(f"[fixtures] tenant + claimify connection ready for org {org_id}")


def mint_token(org_id: str) -> str:
    from shared.auth.jwt_provider import JWTProvider

    private_key = Path("/opt/hiva/keys/jwt-test-private.pem").read_text()
    public_key = Path("/opt/hiva/keys/jwt-public.pem").read_text()
    provider = JWTProvider(private_key=private_key, public_key=public_key, issuer="hiva-auth")
    return provider.create_access_token(
        user_id="e2e-phase2-claims",
        roles=["org_admin"],
        organization_id=org_id,
        extra_claims={"org_name": "Phase2 Claims E2E Org"},
    )


async def verify(base_url: str, token: str, claim_id: str) -> int:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}

    async with httpx.AsyncClient(base_url=base_url, timeout=180.0, headers=headers) as client:
        # 1. Catalogue advertises the whole family to an org_admin.
        resp = await client.get("/api/v2/capabilities")
        resp.raise_for_status()
        catalogue = resp.json()
        if isinstance(catalogue, dict):
            catalogue = catalogue.get("capabilities", [])
        names = {c["name"] for c in catalogue}
        missing = set(CAPABILITIES) - names
        print(f"[catalogue] {len(names)} capabilities visible; claims family missing: {missing or 'none'}")
        if missing:
            failures.append(f"catalogue missing {missing}")

        # 2. Contract endpoint serves derived JSON Schema.
        resp = await client.get("/api/v2/capabilities/claims.price_integrity")
        resp.raise_for_status()
        schema = resp.json()["input_schema"]
        assert "claim_id" in schema["properties"], "input schema lacks claim_id"
        print("[describe] claims.price_integrity serves its derived input schema")

        # 3. Invoke every capability against the real claim.
        results = {}
        for name in CAPABILITIES:
            payload = {"payload": {"claim_id": claim_id}}
            if name == "claims.validate":
                payload["payload"]["include_ai_recommendation"] = False
            resp = await client.post(f"/api/v2/capabilities/{name}/invoke", json=payload)
            body = resp.json()
            ok = resp.status_code == 200 and body.get("success") is True
            results[name] = body
            status_line = f"[invoke] {name}: HTTP {resp.status_code}, success={body.get('success')}, {body.get('execution_ms')}ms"
            print(status_line)
            if not ok:
                failures.append(f"{name}: {json.dumps(body)[:300]}")

        # 4. Spot-check semantic consistency across the family (same upstream run semantics).
        if not failures:
            validate = results["claims.validate"]["output"]
            price = results["claims.price_integrity"]["output"]
            quality = results["claims.quality_score"]["output"]
            impact = results["claims.financial_impact"]["output"]

            print(f"[semantic] vetting_status={validate['vetting_status']}, "
                  f"findings={len(validate['findings'])}")
            print(f"[semantic] price: {price['lines_evaluated']} lines, "
                  f"over={price['overbilled_amount']} under={price['underbilled_amount']} "
                  f"unvalidatable={price['unvalidatable_lines']} verdict={price['verdict']}")
            print(f"[semantic] quality: score={quality['quality']['score']} "
                  f"grade={quality['quality']['grade']} "
                  f"completeness_deduction={quality['quality']['completeness_deduction']}")
            print(f"[semantic] impact: submitted={impact['impact']['total_submitted']} "
                  f"recommended={impact['impact']['total_recommended']} "
                  f"unvalidatable={impact['impact']['unvalidatable_amount']}")

            if price["lines_evaluated"] == 0:
                failures.append("price_integrity evaluated zero lines for a claim with lines")
            if quality["vetting_status"] != validate["vetting_status"]:
                failures.append("quality_score and validate disagree on vetting_status")

        # 5. Unauthorized role really gets 403 (org_viewer must not see or invoke).
        viewer_token = _viewer_token()
        resp = await client.post(
            f"/api/v2/capabilities/claims.validate/invoke",
            json={"payload": {"claim_id": claim_id}},
            headers={"Authorization": f"Bearer {viewer_token}"},
        )
        print(f"[authz] org_viewer invoking claims.validate → HTTP {resp.status_code}")
        if resp.status_code != 403:
            failures.append(f"org_viewer got {resp.status_code}, expected 403")

    return _report(failures)


def _viewer_token() -> str:
    from shared.auth.jwt_provider import JWTProvider

    provider = JWTProvider(
        private_key=Path("/opt/hiva/keys/jwt-test-private.pem").read_text(),
        public_key=Path("/opt/hiva/keys/jwt-public.pem").read_text(),
        issuer="hiva-auth",
    )
    return provider.create_access_token(
        user_id="e2e-phase2-viewer", roles=["org_viewer"], organization_id=ARGS.org_id
    )


async def verify_audit(claim_capability_count: int) -> list[str]:
    """Every successful invocation must have left audit rows in the hash-chained store."""
    from app.core.database import async_session
    from sqlalchemy import text

    async with async_session() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT action, count(*) FROM audit_events "
                    "WHERE action LIKE 'capability.%' AND actor_id = 'e2e-phase2-claims' "
                    "GROUP BY action"
                )
            )
        ).all()
    print(f"[audit] rows by action for this run's actor: {dict(rows)}")
    problems = []
    counts = dict(rows)
    if counts.get("capability.invoked", 0) < claim_capability_count:
        problems.append(
            f"expected ≥{claim_capability_count} capability.invoked audit rows, "
            f"found {counts.get('capability.invoked', 0)}"
        )
    return problems


def _report(failures: list[str]) -> int:
    print("\n" + "=" * 60)
    if failures:
        print(f"E2E FAILED — {len(failures)} problem(s):")
        for f in failures:
            print(f"  ✗ {f}")
        return 1
    print("E2E PASSED — full chain verified against real infrastructure.")
    return 0


async def main() -> int:
    await ensure_fixtures(ARGS.org_id, ARGS.api_key)
    token = mint_token(ARGS.org_id)
    code = await verify(ARGS.base_url, token, ARGS.claim_id)
    audit_problems = await verify_audit(len(CAPABILITIES))
    if audit_problems:
        for problem in audit_problems:
            print(f"  ✗ {problem}")
        code = 1
    return code


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--org-id", required=True)
    parser.add_argument("--api-key", required=True)
    parser.add_argument("--claim-id", required=True)
    ARGS = parser.parse_args()
    raise SystemExit(asyncio.run(main()))
