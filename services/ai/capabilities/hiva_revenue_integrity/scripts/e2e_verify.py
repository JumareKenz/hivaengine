"""
End-to-end verification of revenue_integrity.assess_claim against real infrastructure.

Same chain as hiva-claims-intelligence's e2e_verify.py, one level up: real RS256 JWT → throwaway
orchestrator → revenue_integrity.assess_claim → (through the real CapabilityHost, five separate
governed invocations) → claims.* → chatbot_platform's live vetting route → the remote HIP MySQL
production claims database. This script proves the composition itself is real — that
assess_claim's output actually reflects five independently-invoked, independently-audited inner
calls — not just that the composite endpoint returns 200.

Run after `services/ai/capabilities/hiva_claims_intelligence/scripts/e2e_verify.py` has already
established the fixtures (org, API key, tenant, claimify connection) against the same throwaway
orchestrator instance:

    cd services/ai/orchestrator
    venv/bin/python ../capabilities/hiva_revenue_integrity/scripts/e2e_verify.py \
        --base-url http://127.0.0.1:8790 \
        --org-id <chatbot_platform org uuid> \
        --claim-id <claim_unique_id present in the HIP DB>
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "orchestrator"))

import app.core.bootstrap  # noqa: F401
import httpx

DOMAIN_CAPABILITIES = {
    "eligibility": "claims.eligibility",
    "price_integrity": "claims.price_integrity",
    "drug_safety": "claims.drug_safety",
    "quality_score": "claims.quality_score",
    "financial_impact": "claims.financial_impact",
}


def mint_token(org_id: str) -> str:
    from shared.auth.jwt_provider import JWTProvider

    provider = JWTProvider(
        private_key=Path("/opt/hiva/keys/jwt-test-private.pem").read_text(),
        public_key=Path("/opt/hiva/keys/jwt-public.pem").read_text(),
        issuer="hiva-auth",
    )
    return provider.create_access_token(
        user_id="e2e-phase2-revenue-integrity", roles=["org_admin"], organization_id=org_id
    )


async def verify(base_url: str, token: str, claim_id: str) -> tuple[int, str | None]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    composite_correlation_id: str | None = None

    async with httpx.AsyncClient(base_url=base_url, timeout=300.0, headers=headers) as client:
        resp = await client.get("/api/v2/capabilities/revenue_integrity.assess_claim")
        resp.raise_for_status()
        descriptor = resp.json()
        print(f"[describe] dependencies declared: {descriptor['dependencies']}")
        if set(descriptor["dependencies"]) != set(DOMAIN_CAPABILITIES.values()):
            failures.append("declared dependencies don't match the composed claims.* family")

        resp = await client.post(
            "/api/v2/capabilities/revenue_integrity.assess_claim/invoke",
            json={"payload": {"claim_id": claim_id}},
        )
        body = resp.json()
        print(f"[invoke] HTTP {resp.status_code}, success={body.get('success')}, "
              f"{body.get('execution_ms')}ms")
        if resp.status_code != 200 or not body.get("success"):
            failures.append(f"composite invocation failed: {body}")
            return _report(failures), composite_correlation_id

        composite_correlation_id = body.get("correlation_id")
        output = body["output"]
        assessment = output["assessment"]
        domains = output["domains"]
        print(f"[assessment] action={assessment['action']} degraded={assessment['degraded']}")
        for line in assessment["rationale"]:
            print(f"  rationale: {line}")

        if set(domains) != set(DOMAIN_CAPABILITIES):
            failures.append(f"domains present {set(domains)} != expected {set(DOMAIN_CAPABILITIES)}")
        for domain, name in DOMAIN_CAPABILITIES.items():
            outcome = domains.get(domain, {})
            print(f"[domain] {domain} ({name}): ok={outcome.get('ok')}")
            if outcome.get("capability") != name:
                failures.append(f"domain {domain} ran the wrong capability: {outcome.get('capability')}")

        # Cross-check: invoke claims.price_integrity directly and confirm the composite's
        # embedded domain result matches it field-for-field — proof the composite consumed a
        # real inner invocation rather than synthesizing its own numbers.
        direct = await client.post(
            "/api/v2/capabilities/claims.price_integrity/invoke",
            json={"payload": {"claim_id": claim_id}},
        )
        direct_output = direct.json().get("output", {})
        embedded = domains.get("price_integrity", {}).get("output", {})
        print(f"[cross-check] direct overbilled_amount={direct_output.get('overbilled_amount')} "
              f"vs embedded={embedded.get('overbilled_amount')}")
        if direct_output.get("overbilled_amount") != embedded.get("overbilled_amount"):
            failures.append("composite's embedded price_integrity result diverges from a direct call")

    return _report(failures), composite_correlation_id


async def verify_prior_auth_flag(base_url: str, token: str, claim_id: str) -> list[str]:
    """Phase 3: claims.prior_authorization_flag cross-checked against claims.drug_safety's
    restriction_flags on the same real claim — proof the narrower lens agrees with the broader
    one it's derived from, against real upstream data, not a mock."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, timeout=120.0, headers=headers) as client:
        pa = await client.post(
            "/api/v2/capabilities/claims.prior_authorization_flag/invoke",
            json={"payload": {"claim_id": claim_id}},
        )
        drug = await client.post(
            "/api/v2/capabilities/claims.drug_safety/invoke",
            json={"payload": {"claim_id": claim_id}},
        )
    pa_body, drug_body = pa.json(), drug.json()
    print(f"[prior_auth_flag] HTTP {pa.status_code}, success={pa_body.get('success')}")
    print(f"[drug_safety] HTTP {drug.status_code}, success={drug_body.get('success')}")
    if pa.status_code != 200 or not pa_body.get("success"):
        return [f"claims.prior_authorization_flag invocation failed: {pa_body}"]
    if drug.status_code != 200 or not drug_body.get("success"):
        return [f"claims.drug_safety invocation failed: {drug_body}"]

    pa_out, drug_out = pa_body["output"], drug_body["output"]
    drug_requires_pa = "REQUIRES_PRIOR_AUTH" in (drug_out.get("restriction_flags") or [])
    pa_flagged = pa_out["lines_requiring_prior_auth"] > 0
    print(
        f"[cross-check] drug_safety flags REQUIRES_PRIOR_AUTH={drug_requires_pa} vs "
        f"prior_auth_flag lines_requiring_prior_auth={pa_out['lines_requiring_prior_auth']} "
        f"verdict={pa_out['verdict']}"
    )
    if drug_requires_pa != pa_flagged:
        failures.append(
            "claims.prior_authorization_flag disagrees with claims.drug_safety's "
            f"REQUIRES_PRIOR_AUTH flag on the same claim (drug_safety={drug_requires_pa}, "
            f"prior_auth_flag={pa_flagged})"
        )
    if pa_flagged and pa_out["verdict"] is not False:
        failures.append(f"lines flagged but verdict is {pa_out['verdict']!r}, expected False")
    return failures


async def verify_portfolio_report(
    base_url: str, token: str, claim_ids: list[str]
) -> list[str]:
    """Phase 3: revenue_integrity.portfolio_report against real claim(s) — proof the composite's
    aggregates are internally consistent and reporting.render actually produced a decodable CSV,
    not just a 200."""
    import base64
    import csv
    import io

    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, timeout=300.0, headers=headers) as client:
        resp = await client.post(
            "/api/v2/capabilities/revenue_integrity.portfolio_report/invoke",
            json={"payload": {"claim_ids": claim_ids, "format": "csv"}},
        )
    body = resp.json()
    print(
        f"[portfolio_report] HTTP {resp.status_code}, success={body.get('success')}, "
        f"{body.get('execution_ms')}ms"
    )
    if resp.status_code != 200 or not body.get("success"):
        return [f"portfolio_report invocation failed: {body}"]

    output = body["output"]
    print(
        f"[portfolio_report] claims_evaluated={output['claims_evaluated']} "
        f"claims_failed={output['claims_failed']} totals={output['totals']}"
    )
    if output["claims_evaluated"] != len(claim_ids):
        failures.append(
            f"claims_evaluated={output['claims_evaluated']} != {len(claim_ids)} claim_ids given"
        )

    csv_bytes = base64.b64decode(output["report"]["content_base64"])
    rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8"))))
    print(f"[portfolio_report] decoded CSV: {len(rows)} rows (incl. header)")
    if len(rows) - 1 != output["claims_evaluated"]:
        failures.append(
            f"CSV has {len(rows) - 1} data row(s), expected {output['claims_evaluated']}"
        )

    # Internal consistency: if every claim in the list is identical (the common case when only
    # one real claim id is available), the totals must be exactly N times the single-claim value.
    if len(set(claim_ids)) == 1 and output["claims_failed"] == 0:
        n = len(claim_ids)
        single = await client_price_integrity_underbilled(base_url, token, claim_ids[0])
        expected_underbilled = round(single * n, 2)
        actual = output["totals"]["underbilled_amount"]
        print(
            f"[cross-check] {n} x claims.price_integrity.underbilled_amount={single} = "
            f"{expected_underbilled} vs portfolio totals.underbilled_amount={actual}"
        )
        if abs(actual - expected_underbilled) > 0.01:
            failures.append(
                f"portfolio underbilled_amount {actual} != {n} x single-claim value "
                f"{expected_underbilled}"
            )
    return failures


async def client_price_integrity_underbilled(base_url: str, token: str, claim_id: str) -> float:
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, timeout=60.0, headers=headers) as client:
        resp = await client.post(
            "/api/v2/capabilities/claims.price_integrity/invoke",
            json={"payload": {"claim_id": claim_id}},
        )
    return float(resp.json().get("output", {}).get("underbilled_amount") or 0.0)


async def verify_audit_tree(correlation_id: str | None) -> list[str]:
    """The composite's one caller-visible invocation must have left SIX audit pairs (one outer +
    five inner), all sharing the composite's own correlation id — the tree structure
    docs/platform/README.md's "Cross-cutting guarantees" promises for any composed invocation.
    Scoped to that one correlation id specifically (not just this actor) so a second, unrelated
    call made later in the same script (the price_integrity cross-check) can't be miscounted as
    part of the tree."""
    if not correlation_id:
        return ["composite invocation never returned a correlation_id to scope the audit query by"]

    from app.core.database import async_session
    from sqlalchemy import text

    async with async_session() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT action, resource_id FROM audit_events "
                    "WHERE actor_id = 'e2e-phase2-revenue-integrity' "
                    "AND details->>'correlation_id' = :corr ORDER BY seq"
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
    if len(invoked) != 6:
        problems.append(f"expected 6 capability.invoked rows (1 outer + 5 inner), got {len(invoked)}")
    if len(succeeded) != 6:
        problems.append(f"expected 6 capability.succeeded rows, got {len(succeeded)}")
    resources = {r.resource_id for r in invoked}
    expected_resources = {"revenue_integrity.assess_claim@0.1.0"} | {
        f"{name}@0.1.0" for name in DOMAIN_CAPABILITIES.values()
    }
    if resources != expected_resources:
        problems.append(f"invoked resources {resources} != expected {expected_resources}")
    return problems


def _report(failures: list[str]) -> int:
    print("\n" + "=" * 60)
    if failures:
        print(f"E2E FAILED — {len(failures)} problem(s):")
        for f in failures:
            print(f"  ✗ {f}")
        return 1
    print("E2E PASSED — composite verified against real infrastructure.")
    return 0


async def main() -> int:
    token = mint_token(ARGS.org_id)
    code, correlation_id = await verify(ARGS.base_url, token, ARGS.claim_id)
    problems = await verify_audit_tree(correlation_id)
    if problems:
        for p in problems:
            print(f"  ✗ {p}")
        code = 1

    # Phase 3 additions — see docs/platform/PHASE3-REVENUE-INTELLIGENCE.md
    pa_problems = await verify_prior_auth_flag(ARGS.base_url, token, ARGS.claim_id)
    if pa_problems:
        for p in pa_problems:
            print(f"  ✗ {p}")
        code = 1

    portfolio_claim_ids = (
        ARGS.claim_ids.split(",") if ARGS.claim_ids else [ARGS.claim_id, ARGS.claim_id]
    )
    portfolio_problems = await verify_portfolio_report(ARGS.base_url, token, portfolio_claim_ids)
    if portfolio_problems:
        for p in portfolio_problems:
            print(f"  ✗ {p}")
        code = 1

    return code


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--org-id", required=True)
    parser.add_argument("--claim-id", required=True)
    parser.add_argument(
        "--claim-ids",
        default=None,
        help="Comma-separated claim ids for revenue_integrity.portfolio_report. Defaults to "
        "--claim-id repeated twice, so the portfolio path is exercised with real data even when "
        "only one known-good claim id is available.",
    )
    ARGS = parser.parse_args()
    raise SystemExit(asyncio.run(main()))
