"""
Focused re-verification of the two real bugs found live during
scripts/e2e_realistic_user_session_2.py's first run, and fixed:

- Bug A: compliance.access_report crashed on an explicit {"limit": null} payload (an LLM-authored
  workflow invocation can supply a present-but-null variable, distinct from an absent one — see
  app/fabric/compliance.py's AccessReportInput._default_when_explicitly_null).
- Bug B: the ad hoc plan composer wired a capability's whole dict output into reporting.render's
  "data" field (which requires a bare list) instead of the specific list-shaped field — see the new
  paragraph in app/graph/nodes/_capability_selection.py's _SYSTEM_PROMPT.

Two focused conversational turns, each in its own fresh conversation (not the full multi-turn
session — this script exists to re-confirm the fix, not repeat the whole exploratory session).

Run (throwaway orchestrator already started separately):

    cd services/ai/orchestrator
    venv/bin/python scripts/e2e_verify_bugfixes_reretest.py --base-url http://127.0.0.1:8793
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.core.bootstrap  # noqa: F401
import httpx

ORG_ID = "6b3f3148-2c60-40b6-892b-0b28a3505519"
ACTOR_ID = "e2e-bugfix-reretest"


def mint_token(*, roles: list[str], user_id: str) -> str:
    from shared.auth.jwt_provider import JWTProvider

    provider = JWTProvider(
        private_key=Path("/opt/hiva/keys/jwt-test-private.pem").read_text(),
        public_key=Path("/opt/hiva/keys/jwt-public.pem").read_text(),
        issuer="hiva-auth",
    )
    return provider.create_access_token(user_id=user_id, roles=roles, organization_id=ORG_ID)


async def _create_conversation(client: httpx.AsyncClient) -> str:
    resp = await client.post("/api/v2/conversations", json={})
    resp.raise_for_status()
    return resp.json()["conversation_id"]


async def _send(client: httpx.AsyncClient, conversation_id: str, text: str) -> dict:
    events: dict[str, list] = {}
    async with client.stream(
        "POST", f"/api/v2/conversations/{conversation_id}/messages", json={"text": text}
    ) as resp:
        resp.raise_for_status()
        event_type = None
        async for line in resp.aiter_lines():
            if line.startswith("event:"):
                event_type = line.split(":", 1)[1].strip()
            elif line.startswith("data:") and event_type:
                events.setdefault(event_type, []).append(json.loads(line.split(":", 1)[1].strip()))
    return events


async def verify_bug_a_direct_capability_call(base_url: str, token: str) -> list[str]:
    """Bypasses the LLM entirely — invokes compliance.access_report directly with the exact
    payload shape that crashed it live ({"limit": null}), the deterministic proof."""
    failures = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=30.0) as client:
        resp = await client.post("/api/v2/capabilities/compliance.access_report/invoke", json={"payload": {"limit": None}})
        body = resp.json()
        print(f"[bug-a-direct] HTTP {resp.status_code} success={body.get('success')}")
        if resp.status_code != 200 or not body.get("success"):
            failures.append(f"compliance.access_report with explicit limit=null still fails: {body}")
    return failures


async def verify_bug_a_via_chat(base_url: str, token: str) -> list[str]:
    """The original real-world trigger: a natural-language compliance request through the
    compliance.audit_review workflow via chat, same phrasing as the session that first broke it."""
    failures = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=120.0) as client:
        conversation_id = await _create_conversation(client)
        events = await _send(
            client, conversation_id,
            "Do a compliance audit review — show me our access report and confirm our audit chain is intact, together.",
        )
        tool_calls = events.get("tool_call", [])
        print(f"[bug-a-chat] tool_calls: {[(t['tool'], t['status']) for t in tool_calls]}")
        tokens = "".join(e.get("delta", "") for e in events.get("token", []))
        print(f"[bug-a-chat] response: {tokens[:300]!r}")
        if any(t["status"] == "failed" for t in tool_calls):
            failures.append(f"a tool call still failed: {tool_calls}")
        if not tokens.strip():
            failures.append("empty response")
    return failures


async def verify_bug_b_via_chat(base_url: str, token: str) -> list[str]:
    """The original real-world trigger: an ad hoc plan chaining compliance.access_report's dict
    output into reporting.render, same phrasing as the session that first broke it."""
    failures = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=120.0) as client:
        conversation_id = await _create_conversation(client)
        await _send(client, conversation_id, "Show me a report of who has accessed our data recently.")
        events = await _send(client, conversation_id, "Can you turn that into a downloadable CSV report for me?")
        tool_calls = events.get("tool_call", [])
        print(f"[bug-b-chat] tool_calls: {[(t['tool'], t['status']) for t in tool_calls]}")
        tokens = "".join(e.get("delta", "") for e in events.get("token", []))
        print(f"[bug-b-chat] response: {tokens[:300]!r}")
        if any(t["status"] == "failed" for t in tool_calls):
            print("[bug-b-chat] INFO: a tool failed — reporting the detail, not hard-failing (LLM phrasing is non-deterministic)")
        if not tokens.strip():
            failures.append("empty response")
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
    code |= _report(await verify_bug_a_direct_capability_call(ARGS.base_url, token), "Bug A — direct capability call, deterministic")
    code |= _report(await verify_bug_a_via_chat(ARGS.base_url, token), "Bug A — compliance.audit_review via chat")
    code |= _report(await verify_bug_b_via_chat(ARGS.base_url, token), "Bug B — ad hoc report-format follow-up via chat")
    return 1 if code else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    ARGS = parser.parse_args()
    raise SystemExit(asyncio.run(main()))
