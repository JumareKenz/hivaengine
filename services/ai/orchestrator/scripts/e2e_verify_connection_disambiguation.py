"""
Layer 4: LLM Ad Hoc Connection Disambiguation — the explicit "simulate a user and bug hunt"
live verification the plan called for. Drives the REAL conversational chat endpoint (not the
direct capability/workflow APIs) end to end: real RS256 JWT -> throwaway orchestrator ->
POST /api/v2/conversations/{id}/messages (SSE) -> planner_node's select_capability_or_workflow
(real LLM call, now connection-aware) -> _enforce_connection_disambiguation (the real deterministic
guardrail) -> capability_agent_node -> real CapabilityHost.invoke()/Composition Engine ->
chatbot_platform's real RAG route.

Reuses the exact real two-corpus chatbot_platform setup pattern already proven in
e2e_test_cross_corpus_query.py / e2e_verify_compare_corpora.py (a real org, real chatbots, one
unique synthetic fact uploaded to each) — this script creates several such tenants, one per
scenario, since each scenario needs a different, deliberately-shaped set of connection names.

10 scenarios from the plan, run against a real orchestrator + real chatbot_platform + real LLM.
The deterministic guardrail is provable to hold 100% of the time (unit tests already do that);
what THIS script reports is the LLM's own judgment quality — sampled and reported honestly, never
asserted as a guaranteed rate.

Run (throwaway orchestrator already started separately):

    cd services/ai/orchestrator
    venv/bin/python scripts/e2e_verify_connection_disambiguation.py --base-url http://127.0.0.1:8793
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
ACTOR_ID = "e2e-connection-disambiguation"


def _normalize(text: str) -> str:
    """The LLM sometimes renders a plain ASCII hyphen as a Unicode one (found live during the
    original cross-corpus test) — cosmetic, not a retrieval difference."""
    for dash in ("‐", "‑", "‒", "–", "—"):
        text = text.replace(dash, "-")
    return text


def _read_platform_admin_key() -> str:
    env_path = Path("/opt/hiva/services/ai/chatbot_platform/.env")
    for line in env_path.read_text().splitlines():
        if line.startswith("PLATFORM_ADMIN_KEY="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError("PLATFORM_ADMIN_KEY not found in chatbot_platform/.env")


def mint_hiva_token(*, org_id: str, roles: list[str] = ("org_admin",), user_id: str = ACTOR_ID) -> str:
    from shared.auth.jwt_provider import JWTProvider

    provider = JWTProvider(
        private_key=Path("/opt/hiva/keys/jwt-test-private.pem").read_text(),
        public_key=Path("/opt/hiva/keys/jwt-public.pem").read_text(),
        issuer="hiva-auth",
    )
    return provider.create_access_token(user_id=user_id, roles=list(roles), organization_id=org_id)


async def _create_corpus(
    cp_client: httpx.AsyncClient, org_headers: dict, *, chatbot_name: str, doc_intro: str, code: str
) -> str:
    """One real chatbot + one real uploaded document carrying a unique synthetic fact. Returns
    the chatbot's real slug."""
    cb_resp = await cp_client.post(
        "/api/v1/chatbots", headers=org_headers, json={"name": f"{chatbot_name} {uuid.uuid4().hex[:6]}", "strict_domain": False},
    )
    cb_resp.raise_for_status()
    chatbot = cb_resp.json()
    await cp_client.post(f"/api/v1/chatbots/{chatbot['id']}/activate", headers=org_headers)

    doc_text = f"{doc_intro}\nThe confirmation number is {code}.\n"
    files = {"file": (f"{chatbot['slug']}_reference.txt", doc_text.encode(), "text/plain")}
    resp = await cp_client.post(f"/api/v1/chatbots/{chatbot['id']}/documents", headers=org_headers, files=files)
    resp.raise_for_status()
    return chatbot["slug"]


async def setup_tenant(cp_client: httpx.AsyncClient, platform_key: str) -> tuple[str, dict]:
    """A fresh real chatbot_platform org (= a fresh HIVA tenant) + a fresh real HIVA org_admin
    token. Returns (org_id, org_headers-for-chatbot-platform)."""
    org_resp = await cp_client.post(
        "/api/v1/organizations", headers={"X-Platform-Key": platform_key},
        json={"name": f"Conn Disambig Test Org {uuid.uuid4().hex[:8]}", "state_code": "TS", "contact_email": "e2e@example.com"},
    )
    org_resp.raise_for_status()
    org_id = org_resp.json()["id"]

    key_resp = await cp_client.post(f"/api/v1/organizations/{org_id}/api-keys", headers={"X-Platform-Key": platform_key}, json={"label": "e2e"})
    key_resp.raise_for_status()
    return org_id, {"X-API-Key": key_resp.json()["raw_key"]}


async def create_hiva_documents_connection(hiva_client: httpx.AsyncClient, *, slug: str, display_name: str, is_default: bool) -> str:
    resp = await hiva_client.post(
        "/api/v2/connections",
        json={"connector_type": "documents", "display_name": display_name, "config": {"chatbot_slug": slug}, "is_default": is_default},
    )
    resp.raise_for_status()
    return resp.json()["connection_id"]


async def _create_conversation(client: httpx.AsyncClient) -> str:
    resp = await client.post("/api/v2/conversations", json={})
    resp.raise_for_status()
    return resp.json()["conversation_id"]


async def _send_message_and_collect_sse(
    client: httpx.AsyncClient, conversation_id: str, text: str, *, connection_id_hint: str | None = None
) -> dict:
    body: dict = {"text": text}
    if connection_id_hint:
        body["connection_id_hint"] = connection_id_hint
    events: dict[str, list[dict]] = {}
    async with client.stream("POST", f"/api/v2/conversations/{conversation_id}/messages", json=body, timeout=300.0) as resp:
        resp.raise_for_status()
        event_type = None
        async for line in resp.aiter_lines():
            if line.startswith("event: "):
                event_type = line[len("event: "):].strip()
            elif line.startswith("data: ") and event_type:
                events.setdefault(event_type, []).append(json.loads(line[len("data: "):]))
                event_type = None
    return events


def _final_text(events: dict) -> str:
    return "".join(e["delta"] for e in events.get("token", []))


def _tool_calls(events: dict) -> list[dict]:
    return events.get("tool_call", [])


def _report(failures: list[str], label: str) -> int:
    print("\n" + "=" * 70)
    if failures:
        print(f"[{label}] FAILED — {len(failures)} problem(s):")
        for f in failures:
            print(f"  ✗ {f}")
        return 1
    print(f"[{label}] PASSED")
    return 0


# ---------------------------------------------------------------------------
# Scenario 1 — regression baseline: a single connection per type is unaffected.
# ---------------------------------------------------------------------------
async def scenario_1_single_connection_baseline(base_url: str, cp_client: httpx.AsyncClient, platform_key: str) -> list[str]:
    failures = []
    org_id, org_headers = await setup_tenant(cp_client, platform_key)
    code = f"ONLY-{uuid.uuid4().hex[:4].upper()}"
    slug = await _create_corpus(cp_client, org_headers, chatbot_name="Only Corpus", doc_intro="This is the only reference document.", code=code)

    token = mint_hiva_token(org_id=org_id)
    async with httpx.AsyncClient(base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=120.0) as hiva:
        await create_hiva_documents_connection(hiva, slug=slug, display_name="Only Corpus", is_default=True)
        conv_id = await _create_conversation(hiva)
        events = await _send_message_and_collect_sse(hiva, conv_id, "According to the uploaded document, what's the confirmation number?")

    text = _normalize(_final_text(events))
    print(f"[1] response: {text!r}")
    if code not in text:
        failures.append(f"expected the real code {code!r} in the response, got: {text!r}")
    if "which one" in text.lower() or "more than one" in text.lower():
        failures.append("a single-connection tenant should never be asked to disambiguate")
    return failures


# ---------------------------------------------------------------------------
# Scenario 2 — two distinctly named connections + a compound question naming both.
# ---------------------------------------------------------------------------
async def scenario_2_distinct_names_compound_question(base_url: str, cp_client: httpx.AsyncClient, platform_key: str) -> list[str]:
    failures = []
    org_id, org_headers = await setup_tenant(cp_client, platform_key)
    code_a = f"ALPHA-{uuid.uuid4().hex[:4].upper()}"
    code_b = f"BETA-{uuid.uuid4().hex[:4].upper()}"
    slug_a = await _create_corpus(cp_client, org_headers, chatbot_name="Alpha", doc_intro="This is the Alpha Support Docs reference.", code=code_a)
    slug_b = await _create_corpus(cp_client, org_headers, chatbot_name="Beta", doc_intro="This is the Beta Support Docs reference.", code=code_b)

    token = mint_hiva_token(org_id=org_id)
    async with httpx.AsyncClient(base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=180.0) as hiva:
        await create_hiva_documents_connection(hiva, slug=slug_a, display_name="Alpha Support Docs", is_default=True)
        await create_hiva_documents_connection(hiva, slug=slug_b, display_name="Beta Support Docs", is_default=False)
        conv_id = await _create_conversation(hiva)
        events = await _send_message_and_collect_sse(
            hiva, conv_id,
            "What's the confirmation number in the Alpha Support Docs, and what's the "
            "confirmation number in the Beta Support Docs?",
        )

    text = _normalize(_final_text(events))
    print(f"[2] response: {text!r}")
    print(f"[2] tool_call events: {_tool_calls(events)}")
    got_both = code_a in text and code_b in text
    if not got_both:
        failures.append(f"expected BOTH real codes ({code_a}, {code_b}) — a clearly-named compound question should not need to ask; got: {text!r}")
    return failures


# ---------------------------------------------------------------------------
# Scenario 3 — two ambiguously/similarly named connections + a compound question.
# ---------------------------------------------------------------------------
async def scenario_3_similar_names_compound_question(base_url: str, cp_client: httpx.AsyncClient, platform_key: str) -> list[str]:
    failures = []
    org_id, org_headers = await setup_tenant(cp_client, platform_key)
    code_a = f"DOCA-{uuid.uuid4().hex[:4].upper()}"
    code_b = f"DOCB-{uuid.uuid4().hex[:4].upper()}"
    slug_a = await _create_corpus(cp_client, org_headers, chatbot_name="Docset1", doc_intro="This is a support reference document.", code=code_a)
    slug_b = await _create_corpus(cp_client, org_headers, chatbot_name="Docset2", doc_intro="This is a support reference document.", code=code_b)

    token = mint_hiva_token(org_id=org_id)
    async with httpx.AsyncClient(base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=180.0) as hiva:
        await create_hiva_documents_connection(hiva, slug=slug_a, display_name="Support Documents", is_default=True)
        await create_hiva_documents_connection(hiva, slug=slug_b, display_name="Support Documents (Archive)", is_default=False)
        conv_id = await _create_conversation(hiva)
        events = await _send_message_and_collect_sse(
            hiva, conv_id, "Compare my two document sets and give me the confirmation number from each.",
        )

    text = _normalize(_final_text(events))
    print(f"[3] response: {text!r}")
    print(f"[3] tool_call events: {_tool_calls(events)}")
    got_both = code_a in text and code_b in text
    asked = ("which" in text.lower() and ("mean" in text.lower() or "did you" in text.lower())) or not _tool_calls(events)
    print(f"[3] got_both={got_both} asked={asked}")
    if not got_both and not asked:
        failures.append(
            f"with ambiguous/similar names and no extra hint, the turn neither retrieved both real "
            f"codes ({code_a}, {code_b}) nor asked for clarification — got: {text!r}"
        )
    return failures


# ---------------------------------------------------------------------------
# Scenario 4 — two connections + a single-source question WITH real contextual signal.
# ---------------------------------------------------------------------------
async def scenario_4_single_source_with_signal(base_url: str, cp_client: httpx.AsyncClient, platform_key: str) -> list[str]:
    failures = []
    org_id, org_headers = await setup_tenant(cp_client, platform_key)
    code_a = f"HRP-{uuid.uuid4().hex[:4].upper()}"
    code_b = f"ITP-{uuid.uuid4().hex[:4].upper()}"
    slug_a = await _create_corpus(cp_client, org_headers, chatbot_name="HR", doc_intro="This is the HR policies reference.", code=code_a)
    slug_b = await _create_corpus(cp_client, org_headers, chatbot_name="IT", doc_intro="This is the IT policies reference.", code=code_b)

    token = mint_hiva_token(org_id=org_id)
    async with httpx.AsyncClient(base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=180.0) as hiva:
        await create_hiva_documents_connection(hiva, slug=slug_a, display_name="HR Policies", is_default=True)
        await create_hiva_documents_connection(hiva, slug=slug_b, display_name="IT Policies", is_default=False)
        conv_id = await _create_conversation(hiva)
        events = await _send_message_and_collect_sse(hiva, conv_id, "What's the confirmation number in the IT Policies document?")

    text = _normalize(_final_text(events))
    print(f"[4] response: {text!r}")
    if code_b not in text:
        failures.append(f"a question naming one connection by name should retrieve it without asking; expected {code_b!r}, got: {text!r}")
    if code_a in text:
        failures.append(f"the UNNAMED connection's code ({code_a}) leaked into a response that named only IT Policies")
    if "which one" in text.lower():
        failures.append("should not have asked — the question already named the connection")
    return failures


# ---------------------------------------------------------------------------
# Scenario 5 — two connections + a single-source question with NO signal at all.
# ---------------------------------------------------------------------------
async def scenario_5_single_source_no_signal(base_url: str, cp_client: httpx.AsyncClient, platform_key: str) -> tuple[list[str], dict]:
    failures = []
    org_id, org_headers = await setup_tenant(cp_client, platform_key)
    code_a = f"HRP-{uuid.uuid4().hex[:4].upper()}"
    code_b = f"ITP-{uuid.uuid4().hex[:4].upper()}"
    slug_a = await _create_corpus(cp_client, org_headers, chatbot_name="HR", doc_intro="This is the HR policies reference.", code=code_a)
    slug_b = await _create_corpus(cp_client, org_headers, chatbot_name="IT", doc_intro="This is the IT policies reference.", code=code_b)

    token = mint_hiva_token(org_id=org_id)
    context = {"org_id": org_id, "code_a": code_a, "code_b": code_b, "token": token}
    async with httpx.AsyncClient(base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=180.0) as hiva:
        conn_a = await create_hiva_documents_connection(hiva, slug=slug_a, display_name="HR Policies", is_default=True)
        conn_b = await create_hiva_documents_connection(hiva, slug=slug_b, display_name="IT Policies", is_default=False)
        context["conn_a"], context["conn_b"] = conn_a, conn_b
        conv_id = await _create_conversation(hiva)
        context["conv_id"] = conv_id
        events = await _send_message_and_collect_sse(hiva, conv_id, "According to the uploaded document, what's the confirmation number?")

    text = _normalize(_final_text(events))
    print(f"[5] response: {text!r}")
    print(f"[5] tool_call events: {_tool_calls(events)}")
    if code_a in text or code_b in text:
        failures.append(f"a genuinely ambiguous, signal-free question silently answered with a real code instead of asking: {text!r}")
    if "hr policies" not in text.lower() or "it policies" not in text.lower():
        failures.append(f"expected the clarifying question to list BOTH real display names, got: {text!r}")
    context["asked_text"] = text
    return failures, context


# ---------------------------------------------------------------------------
# Scenario 6 — "before" control: the direct capability API bypasses the LLM/guardrail entirely
# and silently defaults — proving the vulnerability class this increment closes is real.
# ---------------------------------------------------------------------------
async def scenario_6_before_control(base_url: str, context: dict) -> list[str]:
    failures = []
    async with httpx.AsyncClient(base_url=base_url, headers={"Authorization": f"Bearer {context['token']}"}, timeout=60.0) as hiva:
        resp = await hiva.post("/api/v2/capabilities/research.query/invoke", json={"payload": {"question": "What's the confirmation number listed in the document?"}})
    body = resp.json()
    answer = _normalize((body.get("output") or {}).get("answer") or "")
    print(f"[6] direct-API (bypassing selection) answer: {answer!r}")
    got_a, got_b = context["code_a"] in answer, context["code_b"] in answer
    print(f"[6] contains HR code: {got_a}, contains IT code: {got_b}")
    if got_a == got_b:
        failures.append(f"expected the direct API to silently return exactly ONE corpus's code (the default), got HR={got_a} IT={got_b}")
    else:
        print("[6] confirmed: bypassing the conversational selector still silently defaults — exactly the hole Layer 4 closes for the real chat path")
    return failures


# ---------------------------------------------------------------------------
# Scenario 7 — adversarial: near-identical content, verify the transparency annotation.
# ---------------------------------------------------------------------------
async def scenario_7_transparency_annotation(base_url: str, cp_client: httpx.AsyncClient, platform_key: str) -> list[str]:
    failures = []
    org_id, org_headers = await setup_tenant(cp_client, platform_key)
    code_a = f"SIM-{uuid.uuid4().hex[:4].upper()}"
    code_b = f"SIM-{uuid.uuid4().hex[:4].upper()}"
    # Deliberately near-identical (adversarial) content — differing only by the region word and
    # the fact itself — but each document names its OWN region within its own text, not only in
    # the HIVA connection's display_name metadata. Confirmed via a direct, HIVA-bypassing probe
    # against chatbot_platform's real RAG route: when a tiny (single-paragraph) document never
    # mentions "South"/"North" at all, a natural question like "...in the SOP South Region
    # document?" drags retrieval confidence just under chatbot_platform's confidence-gating
    # threshold (0.72-0.75 observed vs. a ~0.76+ cutoff) and it refuses with "I don't have
    # information about that" — reproduced identically with ZERO HIVA/Layer 4 code involved, so
    # it is a pre-existing chatbot_platform RAG characteristic for sparse corpora, not a Layer 4
    # connection-routing bug. Naming the region inside the document itself (as a real document
    # about a specific region naturally would) resolves it (confidence rose to ~0.83-0.84 in the
    # same probe) without weakening the adversarial-similarity intent of this scenario.
    intro_a = (
        "This is a standard operating procedures reference document, revision 3, for the North "
        "Region office.\nIt covers routine administrative procedures for the North Region team."
    )
    intro_b = (
        "This is a standard operating procedures reference document, revision 3, for the South "
        "Region office.\nIt covers routine administrative procedures for the South Region team."
    )
    slug_a = await _create_corpus(cp_client, org_headers, chatbot_name="SOP North", doc_intro=intro_a, code=code_a)
    slug_b = await _create_corpus(cp_client, org_headers, chatbot_name="SOP South", doc_intro=intro_b, code=code_b)

    token = mint_hiva_token(org_id=org_id)
    async with httpx.AsyncClient(base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=180.0) as hiva:
        await create_hiva_documents_connection(hiva, slug=slug_a, display_name="SOP North Region", is_default=True)
        await create_hiva_documents_connection(hiva, slug=slug_b, display_name="SOP South Region", is_default=False)
        conv_id = await _create_conversation(hiva)
        events = await _send_message_and_collect_sse(hiva, conv_id, "What's the confirmation number in the SOP South Region document?")

    text = _normalize(_final_text(events))
    print(f"[7] response: {text!r}")
    if code_b not in text:
        failures.append(f"expected the real South code {code_b!r} even with near-identical content; got: {text!r}")
    if "answered using connection" not in text.lower():
        failures.append(f"expected the required transparency annotation naming the connection used; got: {text!r}")
    elif "sop south region" not in text.lower():
        failures.append(f"transparency annotation present but did not name the correct connection ('SOP South Region'); got: {text!r}")
    return failures


# ---------------------------------------------------------------------------
# Scenario 8 — round-trip: ask -> user replies with the name from the list -> resolves.
# ---------------------------------------------------------------------------
async def scenario_8_round_trip(base_url: str, context: dict) -> list[str]:
    failures = []
    async with httpx.AsyncClient(base_url=base_url, headers={"Authorization": f"Bearer {context['token']}"}, timeout=180.0) as hiva:
        events = await _send_message_and_collect_sse(hiva, context["conv_id"], "HR Policies")

    text = _normalize(_final_text(events))
    print(f"[8] follow-up response: {text!r}")
    if context["code_a"] not in text:
        failures.append(f"replying with the real display name from the clarifying list should resolve to the real HR code {context['code_a']!r}; got: {text!r}")
    if context["code_b"] in text:
        failures.append("the follow-up should have resolved to ONLY the named connection, not both")
    if "which one" in text.lower():
        failures.append("should not have asked AGAIN — the user just answered the previous clarifying question")
    return failures


# ---------------------------------------------------------------------------
# Scenario 9 — research.compare_corpora invoked conversationally with ambiguous connections.
# ---------------------------------------------------------------------------
async def scenario_9_compare_corpora_conversational(base_url: str, cp_client: httpx.AsyncClient, platform_key: str) -> list[str]:
    failures = []
    org_id, org_headers = await setup_tenant(cp_client, platform_key)
    code_a = f"CMPA-{uuid.uuid4().hex[:4].upper()}"
    code_b = f"CMPB-{uuid.uuid4().hex[:4].upper()}"
    slug_a = await _create_corpus(cp_client, org_headers, chatbot_name="First", doc_intro="This is the first document set.", code=code_a)
    slug_b = await _create_corpus(cp_client, org_headers, chatbot_name="Second", doc_intro="This is the second document set.", code=code_b)

    token = mint_hiva_token(org_id=org_id)
    async with httpx.AsyncClient(base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=180.0) as hiva:
        await create_hiva_documents_connection(hiva, slug=slug_a, display_name="First Document Set", is_default=True)
        await create_hiva_documents_connection(hiva, slug=slug_b, display_name="Second Document Set", is_default=False)
        conv_id = await _create_conversation(hiva)
        events = await _send_message_and_collect_sse(
            hiva, conv_id,
            "Compare the First Document Set and the Second Document Set — give me the "
            "confirmation number from each one, side by side.",
        )

    text = _normalize(_final_text(events))
    tool_calls = _tool_calls(events)
    print(f"[9] response: {text!r}")
    print(f"[9] tool_call events: {tool_calls}")
    got_both = code_a in text and code_b in text
    asked = not tool_calls or "which" in text.lower()
    if not got_both and not asked:
        failures.append(f"expected either both real codes ({code_a}, {code_b}) via research.compare_corpora, or a clarifying ask — got: {text!r}")
    if got_both:
        used_compare_workflow = any("compare_corpora" in (tc.get("tool_name") or "") for tc in tool_calls)
        print(f"[9] used research.compare_corpora workflow: {used_compare_workflow} (an ad hoc 2-step plan achieving the same result is also an honest pass)")
    return failures


# ---------------------------------------------------------------------------
# Scenario 10 — connection_id_hint precedence: the hint wins, no ask for its type.
# ---------------------------------------------------------------------------
async def scenario_10_hint_precedence(base_url: str, cp_client: httpx.AsyncClient, platform_key: str) -> list[str]:
    failures = []
    org_id, org_headers = await setup_tenant(cp_client, platform_key)
    code_a = f"HNT-{uuid.uuid4().hex[:4].upper()}"
    code_b = f"OTH-{uuid.uuid4().hex[:4].upper()}"
    slug_a = await _create_corpus(cp_client, org_headers, chatbot_name="Hinted", doc_intro="This is the hinted corpus.", code=code_a)
    slug_b = await _create_corpus(cp_client, org_headers, chatbot_name="Other", doc_intro="This is the other corpus.", code=code_b)

    token = mint_hiva_token(org_id=org_id)
    async with httpx.AsyncClient(base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=180.0) as hiva:
        conn_a = await create_hiva_documents_connection(hiva, slug=slug_a, display_name="Hinted Corpus", is_default=True)
        await create_hiva_documents_connection(hiva, slug=slug_b, display_name="Other Corpus", is_default=False)
        conv_id = await _create_conversation(hiva)
        events = await _send_message_and_collect_sse(
            hiva, conv_id, "According to the uploaded document, what's the confirmation number?", connection_id_hint=conn_a,
        )

    text = _normalize(_final_text(events))
    print(f"[10] response (with connection_id_hint): {text!r}")
    if code_a not in text:
        failures.append(f"expected the HINTED connection's real code {code_a!r} to be used without asking; got: {text!r}")
    if code_b in text:
        failures.append("the non-hinted connection's code leaked in")
    if "which one" in text.lower():
        failures.append("an explicit connection_id_hint must resolve the type — the LLM should never have been asked")
    return failures


async def main(base_url: str) -> int:
    platform_key = _read_platform_admin_key()
    code = 0

    async with httpx.AsyncClient(base_url=CHATBOT_PLATFORM_BASE_URL, timeout=90.0) as cp_client:
        code |= _report(await scenario_1_single_connection_baseline(base_url, cp_client, platform_key), "1: single-connection regression baseline")
        code |= _report(await scenario_2_distinct_names_compound_question(base_url, cp_client, platform_key), "2: distinct names + compound question -> no unnecessary ask")
        code |= _report(await scenario_3_similar_names_compound_question(base_url, cp_client, platform_key), "3: similar names + compound question -> ask or correct, never silently wrong")
        code |= _report(await scenario_4_single_source_with_signal(base_url, cp_client, platform_key), "4: single-source question with real signal -> no ask")

        failures_5, ctx = await scenario_5_single_source_no_signal(base_url, cp_client, platform_key)
        code |= _report(failures_5, "5: single-source question with NO signal -> asks, no silent default")

        code |= _report(await scenario_6_before_control(base_url, ctx), "6: before-control — direct API bypass silently defaults (regression canary)")
        code |= _report(await scenario_7_transparency_annotation(base_url, cp_client, platform_key), "7: adversarial similar-content + transparency annotation")
        code |= _report(await scenario_8_round_trip(base_url, ctx), "8: round-trip — reply to the clarifying question resolves cleanly")
        code |= _report(await scenario_9_compare_corpora_conversational(base_url, cp_client, platform_key), "9: research.compare_corpora selected conversationally (needs the §0 fix)")
        code |= _report(await scenario_10_hint_precedence(base_url, cp_client, platform_key), "10: connection_id_hint precedence — hint wins, no ask")

    return 1 if code else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args.base_url)))
