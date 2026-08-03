"""
A second realistic "day in the life" user session, same posture as
scripts/e2e_realistic_user_session.py (one continuous conversation, real streamed SSE per turn, no
frontend reachable in this environment so the chat API is the honest proxy for "as a user") — this
one deliberately targets workflows/follow-up patterns the FIRST session didn't cover: the Executive
Copilot briefing (autonomous discovery, not a caller-supplied claim id), a follow-up into a
workflow's own just-produced output (not a claim id — a different kind of back-reference),
compliance.audit_review and cdi.literature_review and fhir.observation_terminology_lookup and
knowledge.investigation as WORKFLOWS (the first session only reached their underlying capabilities
individually, or didn't reach them at all), an artifact-edit follow-up (edits_artifact_id), and a
deep back-reference test that spans several intervening heavy turns.

Run (throwaway orchestrator already started separately):

    cd services/ai/orchestrator
    venv/bin/python scripts/e2e_realistic_user_session_2.py --base-url http://127.0.0.1:8793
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

ORG_ID = "6b3f3148-2c60-40b6-892b-0b28a3505519"  # the existing real claims/workflow E2E org
ACTOR_ID = "e2e-realistic-user-2"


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


async def _send_message_and_collect_sse(client: httpx.AsyncClient, conversation_id: str, text: str) -> dict:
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
                data = json.loads(line.split(":", 1)[1].strip())
                events.setdefault(event_type, []).append(data)
    return events


def _artifact_desc(a: dict) -> str:
    spec = a.get("spec") or {}
    detail = spec.get("filename") or spec.get("connectorType") or spec.get("title") or ""
    return f"{a.get('type')}" + (f" ({detail})" if detail else "")


def _summarize_turn(turn_num: int, user_text: str, events: dict, elapsed_s: float) -> tuple[str, bool]:
    tool_calls = events.get("tool_call", [])
    tokens = "".join(e.get("delta", "") for e in events.get("token", []))
    artifacts = events.get("artifact_update", [])
    paused = "paused_for_approval" in events

    lines = [f"\n{'─' * 70}", f"Turn {turn_num} ({elapsed_s:.1f}s) — user says:", f"  {user_text!r}"]

    if tool_calls:
        for tc in tool_calls:
            lines.append(f"  -> tool: {tc.get('tool')!r} status={tc.get('status')!r} ({tc.get('duration_ms')}ms)")
    else:
        lines.append("  -> no tool selected for this turn")

    for a in artifacts:
        lines.append(f"  -> artifact: {_artifact_desc(a)} [id={a.get('artifact_id')}]")

    if paused:
        lines.append("  -> PAUSED FOR APPROVAL")

    reply = tokens.strip() or "(empty response)"
    lines.append(f"  assistant replies:\n    {reply[:500]!r}")

    ok = bool(tokens.strip()) and not any(tc.get("status") == "failed" for tc in tool_calls)
    lines.append(f"  [{'OK' if ok else 'PROBLEM'}]")
    return "\n".join(lines), ok


async def run_session(base_url: str) -> int:
    token = mint_token(roles=["org_admin"], user_id=ACTOR_ID)
    headers = {"Authorization": f"Bearer {token}"}

    turns = [
        "Give me today's claims risk briefing — what should I be worried about?",
        "What's the highest priority item in that list and why is it ranked there?",
        "Now do a compliance audit review — show me our access report and confirm our audit chain is intact, together.",
        "A patient's note says: 'Patient has severe headache and blurred vision. Denies nausea.' "
        "Extract the clinical concepts and find relevant medical literature for each one.",
        "Search our FHIR server for lab observations and look up their real terminology codes for me.",
        "Answer this from our knowledge base: what does our documentation say about claim "
        "resubmission? Also check what our structured claims data shows about resubmission patterns.",
        "Can you turn that last report into a different format for me?",
        "Going back to the risk briefing from earlier — how many items did it flag?",
    ]

    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=300.0) as client:
        conversation_id = await _create_conversation(client)
        print(f"Started conversation {conversation_id} as {ACTOR_ID!r} (org {ORG_ID})")
        print(f"Session: {len(turns)} turns, one continuous conversation, real streamed SSE per turn.\n")

        results: list[bool] = []
        for i, text in enumerate(turns, start=1):
            started = time.monotonic()
            try:
                events = await _send_message_and_collect_sse(client, conversation_id, text)
            except Exception as exc:  # noqa: BLE001 — report the real failure, don't crash the session
                print(f"\n{'─' * 70}\nTurn {i} — user says:\n  {text!r}\n  -> TRANSPORT ERROR: {exc!r}\n  [PROBLEM]")
                results.append(False)
                continue
            elapsed = time.monotonic() - started
            summary, ok = _summarize_turn(i, text, events, elapsed)
            print(summary)
            results.append(ok)

        history_resp = await client.get(f"/api/v2/conversations/{conversation_id}")
        history_resp.raise_for_status()
        messages = history_resp.json()["messages"]
        user_messages = [m for m in messages if m["role"] == "user"]
        assistant_messages = [m for m in messages if m["role"] == "assistant"]
        print(f"\n{'=' * 70}")
        print(f"Persisted history: {len(user_messages)} user message(s), {len(assistant_messages)} assistant message(s)")
        history_ok = len(user_messages) == len(turns) and len(assistant_messages) == len(turns)
        if not history_ok:
            print(f"  [PROBLEM] expected {len(turns)} of each, got {len(user_messages)}/{len(assistant_messages)}")
        else:
            print("  [OK] every turn persisted in order, in the same conversation")

    passed = sum(results)
    print(f"\n{'=' * 70}")
    print(f"SESSION SUMMARY: {passed}/{len(turns)} turns completed without error, history_ok={history_ok}")
    print("(Note: a turn marked OK may still have honestly picked a different capability than the")
    print(" one the question was aimed at — read the transcript above; this summary only tracks")
    print(" transport/tool-failure/empty-response.)")

    return 0 if (passed == len(turns) and history_ok) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run_session(args.base_url)))
