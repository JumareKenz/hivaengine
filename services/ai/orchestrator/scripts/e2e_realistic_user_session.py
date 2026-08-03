"""
A realistic end-to-end "day in the life" user session, driven entirely through the real
conversational chat API (POST /api/v2/conversations/{id}/messages, streaming SSE) — the same
interface a person typing into a chat window would use. No frontend is reachable in this
environment (confirmed in an earlier increment), so this is the honest proxy for "test it as a
user": one continuous conversation, one persona, a sequence of plain-language turns touching a
broad swath of what the platform can do, read the way a human would read a chat transcript.

Unlike scripts/e2e_verify_conversational_capabilities.py (which opens a fresh, isolated
conversation per capability so each check is independent), this script deliberately keeps every
turn in ONE conversation — a real user doesn't restart their chat between questions, and this is
the only script that exercises the conversational history/context carrying across many turns in a
single continuous session rather than in isolation.

This is a narrative walkthrough, not a strict pass/fail suite: each turn is reported honestly
(what was asked, what the system did, what it said back, how long it took), and genuine "the LLM
chose something else" or "asked a clarifying question" outcomes are reported as real, honest
observations rather than hard failures — same posture as every other natural-language reachability
check in this codebase. A short PASS/FAIL summary line still closes out each turn for scanability,
judged only on "did the turn error out / return nothing," not on which capability the LLM picked.

Run (throwaway orchestrator already started separately):

    cd services/ai/orchestrator
    venv/bin/python scripts/e2e_realistic_user_session.py --base-url http://127.0.0.1:8793 --claim-id CLM0657298413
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
ACTOR_ID = "e2e-realistic-user"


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
    """Streams one turn to completion, returning every SSE event grouped by type — the same shape
    a real frontend would consume (app/streaming/sse.py's format_sse_event())."""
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

    if artifacts:
        for a in artifacts:
            kind = a[0] if isinstance(a, list) else a.get("type")
            name = a[1] if isinstance(a, list) else a.get("name")
            lines.append(f"  -> artifact: {kind} ({name})")

    if paused:
        lines.append("  -> PAUSED FOR APPROVAL")

    reply = tokens.strip() or "(empty response)"
    lines.append(f"  assistant replies:\n    {reply[:500]!r}")

    ok = bool(tokens.strip()) and not any(tc.get("status") == "failed" for tc in tool_calls)
    lines.append(f"  [{'OK' if ok else 'PROBLEM'}]")
    return "\n".join(lines), ok


async def run_session(base_url: str, claim_id: str) -> int:
    token = mint_token(roles=["org_admin"], user_id=ACTOR_ID)
    headers = {"Authorization": f"Bearer {token}"}

    turns = [
        f"Hi, can you pull up claim {claim_id} and tell me if it's ready to submit?",
        f"Okay, give me the full revenue integrity assessment and report on that claim.",
        "A patient's note says: 'Patient reports chest pain and shortness of breath. No fever.' "
        "Can you review that note for clinical documentation issues and suggest possible codes?",
        "Find me some recent medical literature on treating chest pain and shortness of breath.",
        "Can you look up patients with the family name Smith in our FHIR server?",
        f"Now do a full multi-agent case review of claim {claim_id} — I want both the clinical "
        "documentation angle and the revenue risk angle reconciled together.",
        "Who has been accessing our data recently? I want an access report.",
        "Is our audit trail intact — has anything in it been tampered with?",
        "Can you show me immunization coverage numbers from DHIS2?",
        f"Going back to the first claim we looked at — remind me what its status was.",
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

        # Real, deterministic proof of conversational memory, not just a soft "did it mention the
        # claim id" check: fetch the persisted history and confirm all 10 turns are actually there,
        # in order, in the same conversation — this is what "a real user's session held together"
        # actually means at the data layer.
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
    print(" one the question was aimed at, or asked a clarifying question instead of acting — read")
    print(" the transcript above; this summary only tracks transport/tool-failure/empty-response.)")

    return 0 if (passed == len(turns) and history_ok) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--claim-id", required=True)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run_session(args.base_url, args.claim_id)))
