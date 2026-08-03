"""
End-to-end verification of the Multi-Connection Querying foundation (layers 1-3) — the actual
proof the earlier `scripts/e2e_test_cross_corpus_query.py` showed was missing: with a real
per-step `connection_id` now wired through the credential resolver, every connector, and the
Composition Engine, `research.compare_corpora` should retrieve BOTH corpora's real facts in one
workflow run, where before only the tenant's single default connection was ever reachable.

Reuses the exact real two-corpus setup pattern already proven in `e2e_test_cross_corpus_query.py`
(a real chatbot_platform org, two real chatbots, one unique synthetic fact uploaded to each) — this
time creating two real HIVA `documents` connections (one default, one explicitly not) and invoking
the new workflow via the real workflow-execution API with `connection_id_a`/`connection_id_b` set
to their real connection ids.

Run (throwaway orchestrator already started separately):

    cd services/ai/orchestrator
    venv/bin/python scripts/e2e_verify_compare_corpora.py --base-url http://127.0.0.1:8793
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

CHATBOT_PLATFORM_BASE_URL = "http://localhost:8400"
ORG_ID = f"e2e-compare-corpora-{uuid.uuid4()}"
ACTOR_ID = "e2e-compare-corpora-test"


def _normalize(text: str) -> str:
    """The LLM sometimes renders a plain ASCII hyphen as a Unicode one — a real, observed
    cosmetic rendering choice (found live during the original cross-corpus test), not a
    retrieval difference. Normalize before substring-matching a fact code."""
    for dash in ("‐", "‑", "‒", "–", "—"):
        text = text.replace(dash, "-")
    return text


def _read_platform_admin_key() -> str:
    env_path = Path("/opt/hiva/services/ai/chatbot_platform/.env")
    for line in env_path.read_text().splitlines():
        if line.startswith("PLATFORM_ADMIN_KEY="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError("PLATFORM_ADMIN_KEY not found in chatbot_platform/.env")


def mint_hiva_token(*, roles: list[str], user_id: str) -> str:
    from shared.auth.jwt_provider import JWTProvider

    provider = JWTProvider(
        private_key=Path("/opt/hiva/keys/jwt-test-private.pem").read_text(),
        public_key=Path("/opt/hiva/keys/jwt-public.pem").read_text(),
        issuer="hiva-auth",
    )
    return provider.create_access_token(user_id=user_id, roles=roles, organization_id=ORG_ID)


async def setup_two_corpora(cp_client: httpx.AsyncClient, platform_key: str) -> tuple[str, str, str, str, str]:
    org_resp = await cp_client.post(
        "/api/v1/organizations",
        headers={"X-Platform-Key": platform_key},
        json={"name": f"Compare Corpora Test Org {uuid.uuid4().hex[:8]}", "state_code": "TS", "contact_email": "e2e@example.com"},
    )
    org_resp.raise_for_status()
    org_id = org_resp.json()["id"]
    print(f"[setup] created real org {org_id}")

    key_resp = await cp_client.post(
        f"/api/v1/organizations/{org_id}/api-keys", headers={"X-Platform-Key": platform_key}, json={"label": "e2e"}
    )
    key_resp.raise_for_status()
    org_api_key = key_resp.json()["raw_key"]
    org_headers = {"X-API-Key": org_api_key}

    slugs = {}
    codes = {}
    for name in ("alpha", "beta"):
        cb_resp = await cp_client.post(
            "/api/v1/chatbots", headers=org_headers,
            json={"name": f"Corpus {name.capitalize()} {uuid.uuid4().hex[:6]}", "strict_domain": False},
        )
        cb_resp.raise_for_status()
        chatbot = cb_resp.json()
        slugs[name] = chatbot["slug"]
        print(f"[setup] created real chatbot {chatbot['id']} slug={chatbot['slug']!r}")

        await cp_client.post(f"/api/v1/chatbots/{chatbot['id']}/activate", headers=org_headers)

        code = f"{name.upper()}-{uuid.uuid4().hex[:4].upper()}"
        codes[name] = code
        doc_text = (
            f"This is the official reference document for {name.capitalize()} operations.\n"
            f"The secret verification code for Corpus {name.capitalize()} is {code}.\n"
        )
        files = {"file": (f"{name}_reference.txt", doc_text.encode(), "text/plain")}
        resp = await cp_client.post(f"/api/v1/chatbots/{chatbot['id']}/documents", headers=org_headers, files=files)
        resp.raise_for_status()
        print(f"[setup] uploaded real document to {name}, status={resp.json().get('status')}")

    return slugs["alpha"], slugs["beta"], codes["alpha"], codes["beta"], org_api_key


async def create_hiva_documents_connection(
    hiva_client: httpx.AsyncClient, *, slug: str, display_name: str, is_default: bool
) -> str:
    resp = await hiva_client.post(
        "/api/v2/connections",
        json={"connector_type": "documents", "display_name": display_name, "config": {"chatbot_slug": slug}, "is_default": is_default},
    )
    resp.raise_for_status()
    return resp.json()["connection_id"]


async def verify_compare_corpora_workflow(
    hiva_client: httpx.AsyncClient, *, connection_id_a: str, connection_id_b: str, code_a: str, code_b: str
) -> list[str]:
    failures = []
    resp = await hiva_client.post(
        "/api/v2/workflows/execute",
        json={
            "name": "research.compare_corpora",
            "variables": {
                "question": "What is the secret verification code?",
                "connection_id_a": connection_id_a,
                "connection_id_b": connection_id_b,
            },
        },
    )
    body = resp.json()
    print(f"[workflow] HTTP {resp.status_code}, success={body.get('success')}")
    if resp.status_code != 200 or not body.get("success"):
        return [f"research.compare_corpora did not succeed: {body}"]

    corpus_a = body["output"]["corpus_a"]
    corpus_b = body["output"]["corpus_b"]
    print(f"[workflow] corpus_a answer: {corpus_a.get('answer')!r}")
    print(f"[workflow] corpus_b answer: {corpus_b.get('answer')!r}")

    got_a = code_a in _normalize(corpus_a.get("answer") or "")
    got_b = code_b in _normalize(corpus_b.get("answer") or "")
    print(f"[workflow] corpus_a contains real alpha code {code_a}: {got_a}")
    print(f"[workflow] corpus_b contains real beta code {code_b}: {got_b}")
    if not got_a:
        failures.append(f"corpus_a step did not return the real alpha code {code_a!r}")
    if not got_b:
        failures.append(f"corpus_b step did not return the real beta code {code_b!r}")

    report = body["output"]["report"]
    csv_bytes = base64.b64decode(report["content_base64"])
    rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8"))))
    print(f"[workflow] report: {len(rows)} rows (incl. header)")
    if len(rows) != 3:  # header + corpus a + corpus b
        failures.append(f"expected 3 report rows (header + 2 corpora), got {len(rows)}")

    return failures


async def verify_default_connection_alone_only_sees_one_corpus(hiva_client: httpx.AsyncClient, *, code_a: str, code_b: str) -> list[str]:
    """Sanity check that the OTHER real bug (a plain research.query call, no per-step override)
    still behaves as it always did — this increment adds a new per-step capability, it doesn't
    change the existing single-connection default behavior."""
    failures = []
    resp = await hiva_client.post(
        "/api/v2/capabilities/research.query/invoke",
        json={"payload": {"question": "What is the secret verification code?"}},
    )
    body = resp.json()
    answer = _normalize((body.get("output") or {}).get("answer") or "")
    print(f"[default-only] answer: {answer!r}")
    got_a, got_b = code_a in answer, code_b in answer
    print(f"[default-only] contains alpha: {got_a}, contains beta: {got_b}")
    if got_a == got_b:
        failures.append(f"expected exactly one corpus's code in a plain default-connection call, got alpha={got_a} beta={got_b}")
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


async def main(base_url: str) -> int:
    platform_key = _read_platform_admin_key()
    async with httpx.AsyncClient(base_url=CHATBOT_PLATFORM_BASE_URL, timeout=60.0) as cp_client:
        alpha_slug, beta_slug, code_a, code_b, _org_api_key = await setup_two_corpora(cp_client, platform_key)

    print(f"\n[facts] alpha corpus ({alpha_slug}) code: {code_a}")
    print(f"[facts] beta corpus ({beta_slug}) code: {code_b}\n")

    token = mint_hiva_token(roles=["org_admin"], user_id=ACTOR_ID)
    headers = {"Authorization": f"Bearer {token}"}
    code = 0
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=90.0) as hiva_client:
        connection_id_a = await create_hiva_documents_connection(hiva_client, slug=alpha_slug, display_name="Corpus Alpha (E2E)", is_default=True)
        connection_id_b = await create_hiva_documents_connection(hiva_client, slug=beta_slug, display_name="Corpus Beta (E2E)", is_default=False)
        print(f"[hiva] created connections: alpha(default)={connection_id_a} beta={connection_id_b}")

        code |= _report(
            await verify_default_connection_alone_only_sees_one_corpus(hiva_client, code_a=code_a, code_b=code_b),
            "sanity: default-connection-only call still sees exactly one corpus",
        )
        code |= _report(
            await verify_compare_corpora_workflow(
                hiva_client, connection_id_a=connection_id_a, connection_id_b=connection_id_b, code_a=code_a, code_b=code_b
            ),
            "research.compare_corpora — BOTH real facts in one run (the actual fix)",
        )

    return 1 if code else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args.base_url)))
