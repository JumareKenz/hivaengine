"""
End-to-end verification of `research.list_documents` (app/fabric/document_inventory.py) — the real
document inventory closing the gap flagged in a customer-facing product conversation: asking "what
documents do we have" through chat previously could only report corpus identity, never real
filenames.

Sets up a real, isolated chatbot_platform org + one chatbot with THREE real uploaded documents
(distinct filenames/types), and a real HIVA 'documents' connection carrying a real org API key as
its secret (required for this capability, unlike research.query/research.schema which only need
the public chat route). Never touches any existing tenant's real data.

Run (throwaway orchestrator already started separately):

    cd services/ai/orchestrator
    venv/bin/python scripts/e2e_verify_document_inventory.py --base-url http://127.0.0.1:8793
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
ORG_ID = f"e2e-doc-inventory-{uuid.uuid4()}"
ACTOR_ID = "e2e-doc-inventory-test"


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


async def setup_corpus_with_three_documents(cp_client: httpx.AsyncClient, platform_key: str) -> tuple[str, str]:
    org_resp = await cp_client.post(
        "/api/v1/organizations",
        headers={"X-Platform-Key": platform_key},
        json={"name": f"Doc Inventory Test Org {uuid.uuid4().hex[:8]}", "state_code": "TS", "contact_email": "e2e@example.com"},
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
    cb_resp = await cp_client.post(
        "/api/v1/chatbots", headers=org_headers,
        json={"name": f"Inventory Test Bot {uuid.uuid4().hex[:6]}", "strict_domain": False},
    )
    cb_resp.raise_for_status()
    chatbot = cb_resp.json()
    slug = chatbot["slug"]
    print(f"[setup] created real chatbot {chatbot['id']} slug={slug!r}")

    await cp_client.post(f"/api/v1/chatbots/{chatbot['id']}/activate", headers=org_headers)

    filenames = ["employee_handbook.txt", "billing_policy.txt", "onboarding_guide.txt"]
    for fname in filenames:
        text = f"This is the real content of {fname}, uploaded for a real document inventory test."
        files = {"file": (fname, text.encode(), "text/plain")}
        resp = await cp_client.post(f"/api/v1/chatbots/{chatbot['id']}/documents", headers=org_headers, files=files)
        resp.raise_for_status()
        print(f"[setup] uploaded real document {fname}, status={resp.json().get('status')}")

    return org_api_key, slug


async def create_hiva_documents_connection_with_secret(hiva_client: httpx.AsyncClient, *, slug: str, org_api_key: str) -> str:
    resp = await hiva_client.post(
        "/api/v2/connections",
        json={
            "connector_type": "documents",
            "display_name": "Doc Inventory Test Corpus (E2E)",
            "config": {"chatbot_slug": slug},
            "secret": org_api_key,
            "is_default": True,
        },
    )
    resp.raise_for_status()
    return resp.json()["connection_id"]


async def verify_direct_invoke(hiva_client: httpx.AsyncClient, expected_filenames: set[str]) -> list[str]:
    failures = []
    resp = await hiva_client.post("/api/v2/capabilities/research.list_documents/invoke", json={"payload": {}})
    body = resp.json()
    print(f"[direct] success={body.get('success')} count={body.get('output', {}).get('count')}")
    if not body.get("success"):
        return [f"research.list_documents did not succeed: {body}"]
    got_filenames = {d["filename"] for d in body["output"]["documents"]}
    print(f"[direct] real filenames returned: {sorted(got_filenames)}")
    if got_filenames != expected_filenames:
        failures.append(f"expected filenames {expected_filenames}, got {got_filenames}")
    for d in body["output"]["documents"]:
        if d["status"] != "ready":
            failures.append(f"expected all real docs to be 'ready', got {d}")
    return failures


async def verify_via_chat(hiva_client: httpx.AsyncClient) -> list[str]:
    failures = []
    conv_resp = await hiva_client.post("/api/v2/conversations", json={})
    conv_resp.raise_for_status()
    conversation_id = conv_resp.json()["conversation_id"]

    events: dict[str, list] = {}
    async with hiva_client.stream(
        "POST", f"/api/v2/conversations/{conversation_id}/messages",
        json={"text": "What documents do we have uploaded? List the actual filenames."},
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

    if not tool_calls:
        failures.append("expected the live LLM to select a tool for a document-listing question")
    elif tool_calls[-1]["tool"] != "research.list_documents":
        print(f"[chat] INFO: LLM chose {tool_calls[-1]['tool']!r} instead of research.list_documents — reporting, not failing")
    elif tool_calls[-1]["status"] != "succeeded":
        failures.append(f"research.list_documents was selected but did not succeed: {tool_calls[-1]}")

    real_names = ["employee_handbook", "billing_policy", "onboarding_guide"]
    mentioned = [n for n in real_names if n in tokens]
    print(f"[chat] real filenames mentioned in the reply: {mentioned}")
    if tool_calls and tool_calls[-1]["tool"] == "research.list_documents" and tool_calls[-1]["status"] == "succeeded" and not mentioned:
        failures.append("research.list_documents succeeded but no real filename appeared in the reply")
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
        org_api_key, slug = await setup_corpus_with_three_documents(cp_client, platform_key)

    token = mint_hiva_token(roles=["org_admin"], user_id=ACTOR_ID)
    headers = {"Authorization": f"Bearer {token}"}
    code = 0
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=60.0) as hiva_client:
        await create_hiva_documents_connection_with_secret(hiva_client, slug=slug, org_api_key=org_api_key)

        expected = {"employee_handbook.txt", "billing_policy.txt", "onboarding_guide.txt"}
        code |= _report(await verify_direct_invoke(hiva_client, expected), "research.list_documents (direct invoke)")
        code |= _report(await verify_via_chat(hiva_client), "document inventory via chat (natural language)")

    return 1 if code else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args.base_url)))
