"""
A third realistic "as a user" session, same posture as the first two (real streamed chat API, no
frontend reachable in this environment). Deliberately avoids revenue_integrity.assess_claim's slow
5-sub-capability chain (observed live to take 60-90s+ per claim against this shared dev
environment's real chatbot_platform upstream) — being a considerate citizen of a shared box, not
just a script-runtime concern. Instead targets ground the first two sessions didn't reach:

- Memory Layer remember/recall ACROSS separate conversations (a real, already-known limitation —
  re-checked honestly, not assumed unchanged).
- A chart-artifact request grounded in real PubMed data.
- An actual content EDIT on a follow-up (not just a format conversion, which the Bug B re-test
  already covered) — proving edits_artifact_id's payload-reuse for a real filter/narrow request.
- Deliberately degenerate input (nonsense text) — must degrade to a plain reply, never a crash.
- A mixed on-topic/off-topic request in one message — a real edge case for the selector.
- A deep back-reference INTO an artifact from several turns earlier, combined with an edit request.

Run (throwaway orchestrator already started separately):

    cd services/ai/orchestrator
    venv/bin/python scripts/e2e_realistic_user_session_3.py --base-url http://127.0.0.1:8793
"""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.core.bootstrap  # noqa: F401
import httpx

ORG_ID = "6b3f3148-2c60-40b6-892b-0b28a3505519"
ACTOR_ID = "e2e-realistic-user-3"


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


def _artifact_desc(a: dict) -> str:
    spec = a.get("spec") or {}
    detail = spec.get("filename") or spec.get("connectorType") or spec.get("title") or ""
    return f"{a.get('type')}" + (f" ({detail})" if detail else "")


def _print_turn(label: str, text: str, events: dict, elapsed_s: float) -> bool:
    tool_calls = events.get("tool_call", [])
    tokens = "".join(e.get("delta", "") for e in events.get("token", []))
    artifacts = events.get("artifact_update", [])

    print(f"\n{'─' * 70}\n{label} ({elapsed_s:.1f}s) — user says:\n  {text!r}")
    if tool_calls:
        for tc in tool_calls:
            print(f"  -> tool: {tc.get('tool')!r} status={tc.get('status')!r} ({tc.get('duration_ms')}ms)")
    else:
        print("  -> no tool selected")
    for a in artifacts:
        print(f"  -> artifact: {_artifact_desc(a)} [id={a.get('artifact_id')}]")
    reply = tokens.strip() or "(empty response)"
    print(f"  assistant replies:\n    {reply[:400]!r}")

    ok = bool(tokens.strip())  # this file's own bar: never crash/empty-reply, tool choice reported not graded
    print(f"  [{'OK' if ok else 'PROBLEM'}]")
    return ok


async def send_and_report(client, conversation_id, label, text) -> tuple[dict, bool]:
    started = time.monotonic()
    try:
        events = await _send(client, conversation_id, text)
    except Exception as exc:  # noqa: BLE001
        print(f"\n{'─' * 70}\n{label} — user says:\n  {text!r}\n  -> TRANSPORT ERROR: {exc!r}\n  [PROBLEM]")
        return {}, False
    ok = _print_turn(label, text, events, time.monotonic() - started)
    return events, ok


async def run_session(base_url: str) -> int:
    token = mint_token(roles=["org_admin"], user_id=ACTOR_ID)
    headers = {"Authorization": f"Bearer {token}"}
    results: list[bool] = []

    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=300.0) as client:
        print("=== Phase 1: Memory Layer remember, then recall in a SEPARATE conversation ===")
        conv_a = await _create_conversation(client)
        _, ok = await send_and_report(
            client, conv_a, "Turn A1",
            "Please remember that I always want dollar amounts included in claim reports, not just percentages.",
        )
        results.append(ok)

        conv_b = await _create_conversation(client)
        _, ok = await send_and_report(
            client, conv_b, "Turn B1 (new conversation)", "What are my reporting preferences?",
        )
        results.append(ok)

        print("\n=== Phase 2: chart + edit + edge cases, one continuous conversation ===")
        conv_c = await _create_conversation(client)

        events, ok = await send_and_report(
            client, conv_c, "Turn C1",
            "Show me a chart of PubMed article counts by publication year for literature on diabetes treatment.",
        )
        results.append(ok)

        _, ok = await send_and_report(
            client, conv_c, "Turn C2 (content edit follow-up)",
            "Can you narrow that down to only articles from 2025 or 2026?",
        )
        results.append(ok)

        _, ok = await send_and_report(
            client, conv_c, "Turn C3 (deliberately degenerate input)",
            "asdkjfhaskjdfh 12345 ??? what even is this",
        )
        results.append(ok)

        _, ok = await send_and_report(
            client, conv_c, "Turn C4 (mixed on-topic/off-topic)",
            "Look up patients named Smith in our FHIR server, and also, tell me a good joke about healthcare billing.",
        )
        results.append(ok)

        _, ok = await send_and_report(
            client, conv_c, "Turn C5 (deep back-reference + edit combined)",
            "Going back to that diabetes literature chart from earlier — can you add the DOI for each article to it?",
        )
        results.append(ok)

    passed = sum(results)
    print(f"\n{'=' * 70}")
    print(f"SESSION SUMMARY: {passed}/{len(results)} turns produced a real, non-empty response without a transport error.")
    print("(Tool selection / correctness is reported per-turn above, not graded in this summary —")
    print(" several of these turns are deliberately open-ended or edge-case probes.)")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run_session(args.base_url)))
