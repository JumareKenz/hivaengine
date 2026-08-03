"""
Empirical test of a specific product question: can HIVA answer one question by drawing on TWO
separate, unrelated document corpora (two different chatbot_platform "chatbots") in a single turn?

Code reading found a real, structural reason to expect "no": `ConnectionCredentialResolver.resolve`
(app/tools/connectors/credential_resolver.py) always calls `ConnectionRepository.get_default`,
ignoring any `connection_id` a caller supplies — every connector (documents.py, rest_api.py,
fhir.py) only ever reaches a tenant's SINGLE default connection of a given type. Separately,
`connection_id` itself is a whole-TURN field (`CapabilityContext.connection_id`, sourced from
`TurnInput.connection_id_hint`, an explicit client-supplied hint) — not something an ad hoc plan's
individual steps can vary. This script proves that live rather than trusting the read alone.

Sets up two REAL, isolated document corpora via chatbot_platform's own real API (org -> api key ->
two chatbots -> one distinct synthetic fact uploaded to each), so the test doesn't touch any
existing tenant's real data. Each fact is a fabricated code string, unambiguous and only findable
in its own corpus, so a real cross-corpus answer is verifiable rather than a coincidence.

Run:
    cd services/ai/orchestrator && source venv/bin/activate
    python scripts/e2e_test_cross_corpus_query.py --base-url http://127.0.0.1:8793
"""

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.core.bootstrap  # noqa: F401
import httpx

CHATBOT_PLATFORM_BASE_URL = "http://localhost:8400"
ORG_ID = f"e2e-cross-corpus-{uuid.uuid4()}"  # a fresh HIVA tenant — never touches the real E2E org
ACTOR_ID = "e2e-cross-corpus-test"


def _normalize(text: str) -> str:
    """The LLM sometimes renders a plain ASCII hyphen as a Unicode one (U+2010/U+2011/U+2013) —
    a real, observed cosmetic rendering choice, not a retrieval difference. Normalize before
    substring-matching a fact code so that variance doesn't register as a false negative."""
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


async def setup_two_corpora(cp_client: httpx.AsyncClient, platform_key: str) -> tuple[str, str, str, str]:
    """Real chatbot_platform calls only — returns (org_api_key, alpha_slug, beta_slug, alpha_code)."""
    org_resp = await cp_client.post(
        "/api/v1/organizations",
        headers={"X-Platform-Key": platform_key},
        json={
            "name": f"Cross-Corpus Test Org {uuid.uuid4().hex[:8]}",
            "state_code": "TS",
            "contact_email": "e2e-test@example.com",
        },
    )
    org_resp.raise_for_status()
    org_id = org_resp.json()["id"]
    print(f"[setup] created real chatbot_platform org {org_id}")

    key_resp = await cp_client.post(
        f"/api/v1/organizations/{org_id}/api-keys",
        headers={"X-Platform-Key": platform_key},
        json={"label": "e2e-cross-corpus-test"},
    )
    key_resp.raise_for_status()
    org_api_key = key_resp.json()["raw_key"]
    print("[setup] created real org API key")

    org_headers = {"X-API-Key": org_api_key}
    slugs = {}
    for name in ("alpha", "beta"):
        cb_resp = await cp_client.post(
            "/api/v1/chatbots",
            headers=org_headers,
            json={
                "name": f"Corpus {name.capitalize()} {uuid.uuid4().hex[:6]}",
                "strict_domain": False,  # avoid domain-keyword gating rejecting synthetic test content
                "enable_grounding": True,
            },
        )
        cb_resp.raise_for_status()
        chatbot = cb_resp.json()
        slugs[name] = chatbot["slug"]
        print(f"[setup] created real chatbot {chatbot['id']} slug={chatbot['slug']!r}")

        activate_resp = await cp_client.post(f"/api/v1/chatbots/{chatbot['id']}/activate", headers=org_headers)
        activate_resp.raise_for_status()
        print(f"[setup] activated {name}")

        code = f"{name.upper()}-{uuid.uuid4().hex[:4].upper()}"
        doc_text = (
            f"This is the official reference document for {name.capitalize()} operations.\n"
            f"The secret verification code for Corpus {name.capitalize()} is {code}.\n"
            f"This code should only ever appear in this specific document."
        )
        files = {"file": (f"{name}_reference.txt", doc_text.encode(), "text/plain")}
        upload_resp = await cp_client.post(
            f"/api/v1/chatbots/{chatbot['id']}/documents", headers=org_headers, files=files
        )
        upload_resp.raise_for_status()
        print(f"[setup] uploaded real document to {name}, status={upload_resp.json().get('status')}")

        if name == "alpha":
            alpha_code = code
        else:
            beta_code = code

    return org_api_key, slugs["alpha"], slugs["beta"], alpha_code, beta_code


async def wait_for_processing(cp_client: httpx.AsyncClient, org_api_key: str, slug: str, name: str) -> None:
    """Documents process inline/synchronously per app/api/v1/documents.py's own upload_document,
    but a real Celery worker for the 'documents' queue is also running in this environment — poll
    briefly rather than assume either path's timing."""
    org_headers = {"X-API-Key": org_api_key}
    cb_resp = await cp_client.get("/api/v1/chatbots", headers=org_headers, params={"page_size": 100})
    cb_resp.raise_for_status()
    chatbot_id = next(c["id"] for c in cb_resp.json()["items"] if c["slug"] == slug)

    for attempt in range(15):
        docs_resp = await cp_client.get(f"/api/v1/chatbots/{chatbot_id}/documents", headers=org_headers)
        docs_resp.raise_for_status()
        items = docs_resp.json()["items"]
        if items and items[0]["status"] == "ready":
            print(f"[setup] {name} document processing: ready")
            return
        if items and items[0]["status"] == "failed":
            raise RuntimeError(f"{name} document processing failed: {items[0]}")
        await asyncio.sleep(2)
    raise RuntimeError(f"{name} document did not finish processing in time")


async def query_direct_on_chatbot_platform(cp_client: httpx.AsyncClient, slug: str, question: str) -> dict:
    """Bypasses HIVA entirely — proves each corpus is independently real and answerable, isolating
    whether a later failure is chatbot_platform's RAG or HIVA's connection-selection layer."""
    resp = await cp_client.post(f"/api/v1/chat/{slug}", json={"message": question, "channel": "test"})
    resp.raise_for_status()
    return resp.json()


async def create_hiva_documents_connection(
    hiva_client: httpx.AsyncClient, *, slug: str, display_name: str, is_default: bool
) -> str:
    resp = await hiva_client.post(
        "/api/v2/connections",
        json={
            "connector_type": "documents",
            "display_name": display_name,
            "config": {"chatbot_slug": slug},
            "is_default": is_default,
        },
    )
    resp.raise_for_status()
    return resp.json()["connection_id"]


async def main(base_url: str) -> int:
    platform_key = _read_platform_admin_key()

    async with httpx.AsyncClient(base_url=CHATBOT_PLATFORM_BASE_URL, timeout=60.0) as cp_client:
        org_api_key, alpha_slug, beta_slug, alpha_code, beta_code = await setup_two_corpora(cp_client, platform_key)
        await wait_for_processing(cp_client, org_api_key, alpha_slug, "alpha")
        await wait_for_processing(cp_client, org_api_key, beta_slug, "beta")

        print(f"\n[facts] alpha corpus ({alpha_slug}) code: {alpha_code}")
        print(f"[facts] beta corpus ({beta_slug}) code: {beta_code}\n")

        print("=== Sanity check: each corpus is independently real and answerable ===")
        alpha_direct = await query_direct_on_chatbot_platform(cp_client, alpha_slug, "What is the secret verification code?")
        print(f"[direct-alpha] answer: {alpha_direct.get('answer', '')[:200]!r}")
        alpha_ok = alpha_code in _normalize(alpha_direct.get("answer", ""))
        print(f"[direct-alpha] contains real alpha code {alpha_code}: {alpha_ok}")

        beta_direct = await query_direct_on_chatbot_platform(cp_client, beta_slug, "What is the secret verification code?")
        print(f"[direct-beta] answer: {beta_direct.get('answer', '')[:200]!r}")
        beta_ok = beta_code in _normalize(beta_direct.get("answer", ""))
        print(f"[direct-beta] contains real beta code {beta_code}: {beta_ok}")

    if not (alpha_ok and beta_ok):
        print("\nSanity check failed — each corpus must be independently answerable before testing "
              "cross-corpus behavior. Stopping here.")
        return 1

    # HIVA side: a fresh tenant, two real 'documents' connections, one default (alpha) one not (beta).
    token = mint_hiva_token(roles=["org_admin"], user_id=ACTOR_ID)
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=60.0) as hiva_client:
        alpha_conn = await create_hiva_documents_connection(
            hiva_client, slug=alpha_slug, display_name="Corpus Alpha (E2E)", is_default=True
        )
        beta_conn = await create_hiva_documents_connection(
            hiva_client, slug=beta_slug, display_name="Corpus Beta (E2E)", is_default=False
        )
        print(f"\n[hiva] created connections: alpha(default)={alpha_conn} beta={beta_conn}")

        print("\n=== Test 1: research.query_pubmed... no — research.query against the DEFAULT connection only ===")
        resp = await hiva_client.post(
            "/api/v2/capabilities/research.query/invoke",
            json={"payload": {"question": "What is the secret verification code?"}},
        )
        body = resp.json()
        answer = (body.get("output") or {}).get("answer", "")
        print(f"[default-only] answer: {answer[:200]!r}")
        norm_answer = _normalize(answer)
        print(f"[default-only] contains alpha code: {alpha_code in norm_answer}, contains beta code: {beta_code in norm_answer}")

        print("\n=== Test 2: the real question — can ONE turn get BOTH corpora's facts via chat? ===")
        conv_resp = await hiva_client.post("/api/v2/conversations", json={})
        conv_resp.raise_for_status()
        conversation_id = conv_resp.json()["conversation_id"]

        events: dict[str, list] = {}
        async with hiva_client.stream(
            "POST", f"/api/v2/conversations/{conversation_id}/messages",
            json={"text": "What are the secret verification codes for Corpus Alpha and Corpus Beta? I need both."},
        ) as resp:
            resp.raise_for_status()
            event_type = None
            async for line in resp.aiter_lines():
                if line.startswith("event:"):
                    event_type = line.split(":", 1)[1].strip()
                elif line.startswith("data:") and event_type:
                    events.setdefault(event_type, []).append(json.loads(line.split(":", 1)[1].strip()))

        tool_calls = events.get("tool_call", [])
        tokens = "".join(e.get("delta", "") for e in events.get("token", []))
        print(f"[chat] tool_calls: {[(t['tool'], t['status']) for t in tool_calls]}")
        print(f"[chat] response: {tokens!r}")
        norm_tokens = _normalize(tokens)
        got_alpha = alpha_code in norm_tokens
        got_beta = beta_code in norm_tokens
        print(f"[chat] contains alpha code ({alpha_code}): {got_alpha}")
        print(f"[chat] contains beta code ({beta_code}): {got_beta}")

    print("\n" + "=" * 70)
    if got_alpha and got_beta:
        print("RESULT: Cross-corpus querying WORKS today — both real facts were retrieved in one turn.")
        return 0
    else:
        print("RESULT: Cross-corpus querying does NOT work today — confirms the code-reading finding:")
        print("  connection selection is fixed to the tenant's single DEFAULT connection per")
        print("  connector type; a second, non-default document corpus is unreachable in one turn.")
        return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args.base_url)))
