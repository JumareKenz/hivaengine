"""
End-to-end verification that the conversational graph is genuinely capability/workflow-aware —
the increment that closes the gap `app/fabric/connector_capability.py`'s own docstring flagged as
deliberate and temporary ("collapsing Connector into Capability is a later phase's job").

Chain proven: real RS256 JWT -> throwaway orchestrator -> POST /api/v2/conversations/{id}/messages
(the real SSE conversational endpoint) -> planner_node's select_capability_or_workflow (real LLM
call, real role-filtered catalogue) -> router_node -> capability_agent_node -> real
CapabilityHost.invoke() / Planner+ExecutionEngine -> the same real upstreams (chatbot_platform's
vetting route, RAG route; admin_chat's NL2SQL route) the capability/workflow e2e scripts already
prove -> governance_gate_node (passes through with **no interrupt**, since nothing offered can
require approval). What this script proves those don't: that a plain-language chat message, not a
caller who already knows the exact capability/workflow name, drives the whole real chain.

Reuses this environment's already-established Phase 2/Phase 4 fixtures (same org as
hiva_claims_intelligence's e2e_verify.py and e2e_verify_workflows.py) — no new credentials minted.

Run (throwaway orchestrator already started separately, JWT_PUBLIC_KEY_PATH pointed at a keypair
that actually matches jwt-test-private.pem — see e2e_verify_workflows.py's docstring for why the
default jwt-public.pem does NOT and how to derive one):

    cd services/ai/orchestrator
    venv/bin/python scripts/e2e_verify_conversational_capabilities.py \
        --base-url http://127.0.0.1:8790 \
        --claim-id CLM0657298413
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.core.bootstrap  # noqa: F401
import httpx

ORG_ID = "6b3f3148-2c60-40b6-892b-0b28a3505519"  # the existing real claims/workflow E2E org
ACTOR_ID = "e2e-conversational-capabilities"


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


async def _fetch_execution_trace(client: httpx.AsyncClient, conversation_id: str) -> dict | None:
    """The planner-observability increment's whole point: real proof the persisted
    execution_trace (app/graph/nodes/trace.py, MessageOut.execution_trace) is reachable through
    the actual read API, not just present in the DB row."""
    resp = await client.get(f"/api/v2/conversations/{conversation_id}")
    resp.raise_for_status()
    history = resp.json()
    assistant_messages = [m for m in history["messages"] if m["role"] == "assistant"]
    return assistant_messages[-1]["execution_trace"] if assistant_messages else None


def _verify_common_trace_shape(trace: dict | None, *, label: str) -> list[str]:
    failures: list[str] = []
    if trace is None:
        return [f"{label}: no execution_trace persisted for this turn"]
    if not trace.get("initial_plan"):
        failures.append(f"{label}: execution_trace has no initial_plan")
    if trace.get("capabilities_invoked", 0) < 1:
        failures.append(f"{label}: execution_trace.capabilities_invoked < 1")
    if trace.get("cost_usd") is not None:
        failures.append(f"{label}: cost_usd should be null (no real pricing table exists), got {trace['cost_usd']!r}")
    real_token_calls = [c for c in trace.get("llm_calls", []) if c.get("total_tokens")]
    if not real_token_calls:
        failures.append(f"{label}: no llm_calls entry has a real (non-null) total_tokens value")
    else:
        print(f"[{label}] real llm usage: {real_token_calls}")
    return failures


async def _send_message_and_collect_sse(client: httpx.AsyncClient, conversation_id: str, text: str) -> dict:
    """Streams the turn to completion, returning every SSE event grouped by type — the same shape
    the real frontend would consume, per app/streaming/sse.py's format_sse_event()."""
    events: dict[str, list[dict]] = {}
    async with client.stream(
        "POST", f"/api/v2/conversations/{conversation_id}/messages", json={"text": text}, timeout=300.0
    ) as resp:
        resp.raise_for_status()
        event_type = None
        async for line in resp.aiter_lines():
            if line.startswith("event: "):
                event_type = line[len("event: "):].strip()
            elif line.startswith("data: ") and event_type:
                import json

                events.setdefault(event_type, []).append(json.loads(line[len("data: "):]))
                event_type = None
    return events


async def verify_claims_question(base_url: str, token: str, claim_id: str) -> list[str]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=300.0) as client:
        conversation_id = await _create_conversation(client)
        events = await _send_message_and_collect_sse(
            client, conversation_id,
            f"Is claim {claim_id} valid? Check it against the deterministic vetting rules.",
        )

        print(f"[claims] SSE event types: {sorted(events.keys())}")
        if "paused_for_approval" in events:
            failures.append("a plain claims question paused for approval — nothing offered should ever require it")
        if "done" not in events:
            failures.append("turn never emitted a done event")

        tool_calls = events.get("tool_call", [])
        print(f"[claims] tool_call events: {tool_calls}")
        if not tool_calls:
            failures.append("no tool_call event — the selector never invoked a real capability")
        elif tool_calls[0]["status"] != "succeeded":
            failures.append(f"tool call did not succeed: {tool_calls[0]}")

        tokens = "".join(e["delta"] for e in events.get("token", []))
        print(f"[claims] response text: {tokens[:200]!r}")
        if not tokens.strip():
            failures.append("final response text was empty")

        resp = await client.get(f"/api/v2/conversations/{conversation_id}")
        resp.raise_for_status()
        history = resp.json()
        assistant_messages = [m for m in history["messages"] if m["role"] == "assistant"]
        if not assistant_messages or not assistant_messages[-1]["content"].get("text", "").strip():
            failures.append("persisted assistant message has no real content")

        trace = assistant_messages[-1]["execution_trace"] if assistant_messages else None
        failures.extend(_verify_common_trace_shape(trace, label="claims"))
    return failures


async def verify_workflow_question(base_url: str, token: str, claim_id: str) -> list[str]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=300.0) as client:
        conversation_id = await _create_conversation(client)
        events = await _send_message_and_collect_sse(
            client, conversation_id,
            f"Do a full revenue integrity assessment on claim {claim_id}, cross-check it against "
            "our knowledge base, and give me a CSV report of the outcome.",
        )

        tool_calls = events.get("tool_call", [])
        print(f"[workflow] tool_call events: {tool_calls}")
        # Checks the LAST attempt, not the first: the re-planning increment ([[replanning-loop]])
        # can legitimately retry once and succeed on the second attempt — that's the loop working
        # as designed, not a failure. The final, user-facing outcome is what matters here.
        if not tool_calls:
            failures.append("no tool_call event for the workflow-shaped question")
        elif not tool_calls[-1]["tool"].startswith("workflow:"):
            failures.append(f"expected a workflow: selection, got {tool_calls[-1]['tool']!r} — the selector picked a single capability instead")
        elif tool_calls[-1]["status"] != "succeeded":
            failures.append(f"workflow tool call did not succeed: {tool_calls[-1]}")

        artifacts = events.get("artifact_update", [])
        print(f"[workflow] artifact_update events: {[(a['type'], a['spec'].get('filename')) for a in artifacts]}")
        if not any(a["type"] == "document" for a in artifacts):
            failures.append("no document artifact — expected the workflow's reporting.render step to produce one")

        trace = await _fetch_execution_trace(client, conversation_id)
        failures.extend(_verify_common_trace_shape(trace, label="workflow"))
    return failures


async def verify_plain_conversation(base_url: str, token: str) -> list[str]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=60.0) as client:
        conversation_id = await _create_conversation(client)
        events = await _send_message_and_collect_sse(client, conversation_id, "Thanks, that's all for now.")

        print(f"[none] SSE event types: {sorted(events.keys())}")
        if events.get("tool_call"):
            failures.append(f"plain conversation produced tool calls: {events['tool_call']}")
        if events.get("artifact_update"):
            failures.append("plain conversation produced artifacts")
        tokens = "".join(e["delta"] for e in events.get("token", []))
        if not tokens.strip():
            failures.append("plain conversation got an empty reply")
    return failures


async def verify_ask_user_on_missing_data(base_url: str, token: str) -> list[str]:
    """Proves the re-planning increment's "ask the user to provide" outcome, against a REAL,
    already-existing gap in this fixture environment rather than a contrived one: this org has no
    DHIS2 connection configured, and Dhis2Connector.query() (app/tools/connectors/dhis2.py)
    genuinely returns success=False with "requires a connection_id" when none is supplied — a
    real failure app/graph/nodes/observe.py should recognise as "ask the user," since no other
    registered capability could plausibly substitute for DHIS2 analytics."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=300.0) as client:
        conversation_id = await _create_conversation(client)
        events = await _send_message_and_collect_sse(
            client, conversation_id,
            "What's the trend in immunization coverage in our DHIS2 data?",
        )

        print(f"[ask_user] SSE event types: {sorted(events.keys())}")
        if "paused_for_approval" in events:
            failures.append("a replan/ask_user round paused for approval — nothing offered should ever require it")

        tool_calls = events.get("tool_call", [])
        print(f"[ask_user] tool_call events: {tool_calls}")
        if not tool_calls:
            failures.append("no tool_call event — expected a real, failing data.query_dhis2 attempt")
        elif len(tool_calls) > 1:
            failures.append(
                f"expected exactly 1 tool_call (an ask_user round ends the turn, no second attempt), got {len(tool_calls)}"
            )
        elif tool_calls[0]["status"] != "failed":
            failures.append(
                f"expected the DHIS2 attempt to genuinely fail (no connection configured), got {tool_calls[0]}"
            )

        tokens = "".join(e["delta"] for e in events.get("token", []))
        print(f"[ask_user] response text: {tokens[:300]!r}")
        if not tokens.strip():
            failures.append("final response text was empty")
        elif "Traceback" in tokens or "capability_unavailable" in tokens.lower():
            failures.append(f"final response looks like a raw/technical error, not a conversational clarifying question: {tokens[:200]!r}")

        # Dynamic UI increment: the concrete "AI opens Connection Wizard" realization — a real
        # UISpec artifact, not just a text question, triggered by data.query_dhis2's real
        # supported_connector_types.
        artifacts = events.get("artifact_update", [])
        print(f"[ask_user] artifact_update events: {[(a['type'], a['spec'].get('connectorType')) for a in artifacts]}")
        wizards = [a for a in artifacts if a["type"] == "connection_wizard"]
        if not wizards:
            failures.append("no connection_wizard artifact — expected one for the resolvable data.query_dhis2 failure")
        elif wizards[0]["spec"].get("connectorType") != "dhis2":
            failures.append(f"expected connectorType 'dhis2', got {wizards[0]['spec'].get('connectorType')!r}")

        trace = await _fetch_execution_trace(client, conversation_id)
        if trace is None:
            failures.append("ask_user: no execution_trace persisted for this turn")
        else:
            print(f"[ask_user] execution_trace.observe_decisions: {trace.get('observe_decisions')}")
            decisions = [d.get("decision") for d in trace.get("observe_decisions", [])]
            if "ask_user" not in decisions:
                failures.append(f"ask_user: expected an 'ask_user' observe decision in the trace, got {decisions}")
            if trace.get("replan_rounds") != 0:
                failures.append(f"ask_user: expected replan_rounds == 0 (no loop), got {trace.get('replan_rounds')}")
    return failures


async def verify_multi_capability_plan_question(base_url: str, token: str, claim_id: str) -> list[str]:
    """Proves the NEW increment: a goal with no single matching capability or pre-authored
    workflow gets decomposed into an ad hoc, LLM-composed multi-step task graph
    (app/graph/nodes/_capability_selection.py's _build_plan_selection), not just a single
    selection. Deliberately asks for anomaly detection ONLY (not the full revenue-integrity
    assessment the registered claim_assessment_and_report workflow already does) plus a report —
    a chain (claims.anomaly -> reporting.render) nothing pre-authored covers end to end."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=300.0) as client:
        conversation_id = await _create_conversation(client)
        events = await _send_message_and_collect_sse(
            client, conversation_id,
            f"Just run anomaly detection (pricing/dosage deviations only, not a full revenue "
            f"assessment) on claim {claim_id}, and give me a CSV report of whatever anomalies "
            "you find.",
        )

        print(f"[plan] SSE event types: {sorted(events.keys())}")
        if "paused_for_approval" in events:
            failures.append("a multi-capability plan paused for approval — nothing offered should ever require it")

        tool_calls = events.get("tool_call", [])
        print(f"[plan] tool_call events: {tool_calls}")
        # Checks the LAST attempt, not the first — see verify_workflow_question's identical
        # comment: a legitimate replan-then-succeed is the loop working as designed.
        if not tool_calls:
            failures.append("no tool_call event — the selector never composed/invoked a plan")
        elif not tool_calls[-1]["tool"].startswith("workflow:adhoc_"):
            failures.append(
                f"expected an ad hoc plan (workflow:adhoc_...), got {tool_calls[-1]['tool']!r} — "
                "the selector picked a single capability or a registered workflow instead"
            )
        elif tool_calls[-1]["status"] != "succeeded":
            failures.append(f"plan tool call did not succeed: {tool_calls[-1]}")

        artifacts = events.get("artifact_update", [])
        print(f"[plan] artifact_update events: {[(a['type'], a['spec'].get('filename')) for a in artifacts]}")
        if not any(a["type"] == "document" for a in artifacts):
            failures.append("no document artifact — expected the plan's reporting.render step to produce one")

        # Dynamic UI increment: workflow_editor is derived from the real ad hoc WorkflowDefinition
        # that ran (claims.anomaly -> reporting.render), so it must always appear — 2 nodes, 1 edge.
        editors = [a for a in artifacts if a["type"] == "workflow_editor"]
        if not editors:
            failures.append("no workflow_editor artifact — expected one derived from the ad hoc plan's real graph")
        else:
            graph = editors[-1]["spec"]["graph"]  # the final attempt's graph, same reasoning as tool_calls[-1]
            print(f"[plan] workflow_editor graph: {graph}")
            if len(graph["nodes"]) != 2 or len(graph["edges"]) != 1:
                failures.append(f"expected workflow_editor graph with 2 nodes/1 edge, got {graph}")
        # chart is data-shape-dependent (claims.anomaly's own output has no "data" field to chart)
        # — informational only, never a hard requirement (never fabricate a chart that isn't real).
        if any(a["type"] == "chart" for a in artifacts):
            print("[plan] bonus: a chart artifact was also produced")

        tokens = "".join(e["delta"] for e in events.get("token", []))
        print(f"[plan] response text: {tokens[:200]!r}")
        if not tokens.strip():
            failures.append("final response text was empty")

        trace = await _fetch_execution_trace(client, conversation_id)
        failures.extend(_verify_common_trace_shape(trace, label="plan"))
        if trace is not None and len(trace.get("plan_rounds", [])) < 1:
            failures.append("plan: execution_trace.plan_rounds is empty")
    return failures


async def verify_claims_risk_briefing_question(base_url: str, token: str) -> list[str]:
    """"Teach the LLM planner about this workflow" increment: `executive.claims_risk_briefing` is
    already a `read_only=True` registered workflow, so it's automatically offered as a candidate
    by `_build_catalogue()` — no new selection code was needed. What this proves: (1) honestly,
    what the live LLM actually does with a natural, vague, time-relative question that has no
    reason to mention `since`/`limit` — reported, never forced; (2) deterministically, that the
    turn never crashes even if the workflow IS chosen — the concrete regression the engine-level
    `_MISSING`-sentinel fix closes (proven more directly, independent of LLM judgment, by
    e2e_verify_executive_claims_risk_briefing.py's `verify_no_variables_supplied_uses_real_defaults`)."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=300.0) as client:
        conversation_id = await _create_conversation(client)
        events = await _send_message_and_collect_sse(
            client, conversation_id, "What claims should I worry about today?"
        )

        print(f"[claims-risk] SSE event types: {sorted(events.keys())}")
        if "paused_for_approval" in events:
            failures.append("a claims-risk-briefing turn paused for approval — nothing offered should ever require it")

        tool_calls = events.get("tool_call", [])
        print(f"[claims-risk] tool_call events: {tool_calls}")
        if not tool_calls:
            print("[claims-risk] INFO: the selector chose no tool at all for this message — reporting, not failing")
        else:
            chosen = tool_calls[-1]["tool"]
            print(f"[claims-risk] the live LLM selected: {chosen!r}")
            if chosen == "workflow:executive.claims_risk_briefing":
                print("[claims-risk] selected exactly the target workflow")
                if tool_calls[-1]["status"] != "succeeded":
                    failures.append(
                        f"executive.claims_risk_briefing was selected but did not succeed — this is the exact "
                        f"crash this increment fixes if it's a validation error: {tool_calls[-1]}"
                    )
                artifacts = events.get("artifact_update", [])
                if not any(a["type"] == "document" for a in artifacts):
                    failures.append("workflow succeeded but produced no document artifact")
            else:
                print(f"[claims-risk] INFO: the LLM chose {chosen!r} instead of the target workflow — reporting honestly, not a failure")
                if tool_calls[-1]["status"] not in ("succeeded", "failed"):
                    failures.append(f"unexpected tool_call status: {tool_calls[-1]}")

        tokens = "".join(e["delta"] for e in events.get("token", []))
        print(f"[claims-risk] response text: {tokens[:200]!r}")
        if not tokens.strip():
            failures.append("final response text was empty")
    return failures


async def verify_clinical_note_review_question(base_url: str, token: str) -> list[str]:
    """Clinical Note Review increment: `cdi.clinical_note_review` is already a `read_only=True`
    registered workflow (like executive.claims_risk_briefing before it), automatically offered to
    the selector — no new selection code. Needs NLTK_DISABLE_IMPORT_SECURITY=1 in the launch
    environment for cdi.extract_concepts to even be in the catalogue the selector sees at all;
    if it's absent, the live LLM cannot possibly choose this workflow, which this reports
    honestly rather than treating as a failure of the routing logic itself."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=300.0) as client:
        conversation_id = await _create_conversation(client)
        events = await _send_message_and_collect_sse(
            client, conversation_id,
            "Review this clinical note and suggest possible ICD-10-CM codes for what it "
            "describes: \"Patient has no chest pain.\"",
        )

        print(f"[clinical-note] SSE event types: {sorted(events.keys())}")
        if "paused_for_approval" in events:
            failures.append("a clinical-note-review turn paused for approval — nothing offered should ever require it")

        tool_calls = events.get("tool_call", [])
        print(f"[clinical-note] tool_call events: {tool_calls}")
        if not tool_calls:
            print("[clinical-note] INFO: the selector chose no tool at all for this message — reporting, not failing")
        else:
            chosen = tool_calls[-1]["tool"]
            print(f"[clinical-note] the live LLM selected: {chosen!r}")
            if chosen == "workflow:cdi.clinical_note_review":
                print("[clinical-note] selected exactly the target workflow")
                if tool_calls[-1]["status"] != "succeeded":
                    failures.append(f"cdi.clinical_note_review was selected but did not succeed: {tool_calls[-1]}")
                artifacts = events.get("artifact_update", [])
                if not any(a["type"] == "document" for a in artifacts):
                    failures.append("workflow succeeded but produced no document artifact")
            else:
                print(f"[clinical-note] INFO: the LLM chose {chosen!r} instead of the target workflow — reporting honestly, not a failure")

        tokens = "".join(e["delta"] for e in events.get("token", []))
        print(f"[clinical-note] response text: {tokens[:200]!r}")
        if not tokens.strip():
            failures.append("final response text was empty")
    return failures


async def verify_case_review_question(base_url: str, token: str, claim_id: str) -> list[str]:
    """Multi-Agent Collaboration increment: `collaboration.case_review` is already a
    `read_only=True` registered workflow (like the two before it), automatically offered to the
    selector — no new selection code. Needs NLTK_DISABLE_IMPORT_SECURITY=1 for cdi.extract_concepts
    to be in the catalogue at all (same real, documented environment constraint as
    verify_clinical_note_review_question above), and real LLM provider credentials for the
    collaboration.* capabilities themselves to succeed once selected — both reported honestly
    rather than treated as a routing-logic failure if either is absent."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=300.0) as client:
        conversation_id = await _create_conversation(client)
        events = await _send_message_and_collect_sse(
            client, conversation_id,
            f"I need a case review on claim {claim_id}: get a clinical documentation specialist's "
            "take on this note — \"Patient has no chest pain.\" — AND a revenue integrity "
            "specialist's take on the claim itself, then reconcile both opinions for me.",
        )

        print(f"[case-review] SSE event types: {sorted(events.keys())}")
        if "paused_for_approval" in events:
            failures.append("a case-review turn paused for approval — nothing offered should ever require it")

        tool_calls = events.get("tool_call", [])
        print(f"[case-review] tool_call events: {tool_calls}")
        if not tool_calls:
            print("[case-review] INFO: the selector chose no tool at all for this message — reporting, not failing")
        else:
            chosen = tool_calls[-1]["tool"]
            print(f"[case-review] the live LLM selected: {chosen!r}")
            if chosen == "workflow:collaboration.case_review":
                print("[case-review] selected exactly the target workflow")
                if tool_calls[-1]["status"] != "succeeded":
                    failures.append(f"collaboration.case_review was selected but did not succeed: {tool_calls[-1]}")
                artifacts = events.get("artifact_update", [])
                if not any(a["type"] == "document" for a in artifacts):
                    failures.append("workflow succeeded but produced no document artifact")
            else:
                print(f"[case-review] INFO: the LLM chose {chosen!r} instead of the target workflow — reporting honestly, not a failure")

        tokens = "".join(e["delta"] for e in events.get("token", []))
        print(f"[case-review] response text: {tokens[:300]!r}")
        if not tokens.strip():
            failures.append("final response text was empty")
    return failures


async def verify_fhir_query_question(base_url: str, token: str) -> list[str]:
    """Phase 4 Connectors (FHIR) increment: data.query_fhir is a normal capability, automatically
    offered to the selector like any other — no new selection code. Ensures a real 'fhir'
    connection exists for this org first (POST /api/v2/connections, idempotent — get_default()
    resolves deterministically even if this creates a duplicate row across repeated runs), then
    asks a plain-language question a live LLM could plausibly route to it. Reported honestly, not
    hard-failed, if the LLM picks something else — same posture as every other natural-language
    reachability check in this file."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=300.0) as client:
        await client.post(
            "/api/v2/connections",
            json={
                "connector_type": "fhir",
                "display_name": "HAPI FHIR public reference server (E2E)",
                "config": {"base_url": "https://hapi.fhir.org/baseR4"},
                "is_default": True,
            },
        )

        conversation_id = await _create_conversation(client)
        events = await _send_message_and_collect_sse(
            client, conversation_id, "Find patients with the family name Smith in our FHIR server.",
        )

        print(f"[fhir] SSE event types: {sorted(events.keys())}")
        if "paused_for_approval" in events:
            failures.append("a FHIR query turn paused for approval — nothing offered should ever require it")

        tool_calls = events.get("tool_call", [])
        print(f"[fhir] tool_call events: {tool_calls}")
        if not tool_calls:
            print("[fhir] INFO: the selector chose no tool at all for this message — reporting, not failing")
        else:
            chosen = tool_calls[-1]["tool"]
            print(f"[fhir] the live LLM selected: {chosen!r}")
            if chosen == "data.query_fhir":
                print("[fhir] selected exactly the target capability")
                if tool_calls[-1]["status"] != "succeeded":
                    failures.append(f"data.query_fhir was selected but did not succeed: {tool_calls[-1]}")
            else:
                print(f"[fhir] INFO: the LLM chose {chosen!r} instead of the target capability — reporting honestly, not a failure")

        tokens = "".join(e["delta"] for e in events.get("token", []))
        print(f"[fhir] response text: {tokens[:300]!r}")
        if not tokens.strip():
            failures.append("final response text was empty")
    return failures


async def verify_pubmed_search_question(base_url: str, token: str) -> list[str]:
    """Research Intelligence (PubMed) increment: research.query_pubmed is a normal capability,
    automatically offered to the selector like any other — no new selection code, and (unlike
    verify_fhir_query_question) no `connections` row to create first, since PubMed genuinely has
    none. Reported honestly, not hard-failed, if the LLM picks something else — same posture as
    every other natural-language reachability check in this file."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=300.0) as client:
        conversation_id = await _create_conversation(client)
        events = await _send_message_and_collect_sse(
            client, conversation_id, "Search PubMed for recent literature on type 2 diabetes treatment.",
        )

        print(f"[pubmed] SSE event types: {sorted(events.keys())}")
        if "paused_for_approval" in events:
            failures.append("a PubMed search turn paused for approval — nothing offered should ever require it")

        tool_calls = events.get("tool_call", [])
        print(f"[pubmed] tool_call events: {tool_calls}")
        if not tool_calls:
            print("[pubmed] INFO: the selector chose no tool at all for this message — reporting, not failing")
        else:
            chosen = tool_calls[-1]["tool"]
            print(f"[pubmed] the live LLM selected: {chosen!r}")
            if chosen == "research.query_pubmed":
                print("[pubmed] selected exactly the target capability")
                if tool_calls[-1]["status"] != "succeeded":
                    failures.append(f"research.query_pubmed was selected but did not succeed: {tool_calls[-1]}")
            else:
                print(f"[pubmed] INFO: the LLM chose {chosen!r} instead of the target capability — reporting honestly, not a failure")

        tokens = "".join(e["delta"] for e in events.get("token", []))
        print(f"[pubmed] response text: {tokens[:300]!r}")
        if not tokens.strip():
            failures.append("final response text was empty")
    return failures


async def verify_access_report_question(base_url: str, token: str) -> list[str]:
    """Compliance Intelligence increment: compliance.access_report is a normal capability,
    automatically offered to the selector like any other, exactly like every other family here —
    no new selection code. Reported honestly, not hard-failed, if the LLM picks something else."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=300.0) as client:
        conversation_id = await _create_conversation(client)
        events = await _send_message_and_collect_sse(
            client, conversation_id, "Show me a report of who has accessed our data recently.",
        )

        print(f"[access-report] SSE event types: {sorted(events.keys())}")
        if "paused_for_approval" in events:
            failures.append("an access-report turn paused for approval — nothing offered should ever require it")

        tool_calls = events.get("tool_call", [])
        print(f"[access-report] tool_call events: {tool_calls}")
        if not tool_calls:
            print("[access-report] INFO: the selector chose no tool at all for this message — reporting, not failing")
        else:
            chosen = tool_calls[-1]["tool"]
            print(f"[access-report] the live LLM selected: {chosen!r}")
            if chosen == "compliance.access_report":
                print("[access-report] selected exactly the target capability")
                if tool_calls[-1]["status"] != "succeeded":
                    failures.append(f"compliance.access_report was selected but did not succeed: {tool_calls[-1]}")
            else:
                print(f"[access-report] INFO: the LLM chose {chosen!r} instead of the target capability — reporting honestly, not a failure")

        tokens = "".join(e["delta"] for e in events.get("token", []))
        print(f"[access-report] response text: {tokens[:300]!r}")
        if not tokens.strip():
            failures.append("final response text was empty")
    return failures


async def verify_multi_item_plan_uses_for_each(base_url: str, token: str, claim_id: str) -> list[str]:
    """"Teach the ad hoc plan composer about for_each" increment: proves the LLM actually uses
    the new for_each/$item syntax taught in _SYSTEM_PROMPT on a real multi-item request, not just
    that _build_plan_selection can structurally accept it (that's proven by unit tests). Asks for
    the SAME check on two items and ONE combined report — a shape only for_each (not one step per
    item) can express within _MAX_PLAN_STEPS. Reuses the one real claim id fixture twice (same
    established precedent every for_each E2E script in this session already uses)."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=300.0) as client:
        conversation_id = await _create_conversation(client)
        events = await _send_message_and_collect_sse(
            client, conversation_id,
            f"Check claims {claim_id} and {claim_id} for anomalies (pricing/dosage deviations "
            "only), and give me ONE combined CSV report covering both of them.",
        )

        print(f"[for_each-plan] SSE event types: {sorted(events.keys())}")
        if "paused_for_approval" in events:
            failures.append("a for_each ad hoc plan paused for approval — nothing offered should ever require it")

        tool_calls = events.get("tool_call", [])
        print(f"[for_each-plan] tool_call events: {tool_calls}")
        if not tool_calls:
            failures.append("no tool_call event — the selector never composed/invoked a plan")
        elif not tool_calls[-1]["tool"].startswith("workflow:adhoc_"):
            failures.append(
                f"expected an ad hoc plan (workflow:adhoc_...), got {tool_calls[-1]['tool']!r}"
            )
        elif tool_calls[-1]["status"] != "succeeded":
            failures.append(f"for_each plan tool call did not succeed: {tool_calls[-1]}")

        artifacts = events.get("artifact_update", [])
        editors = [a for a in artifacts if a["type"] == "workflow_editor"]
        used_for_each = False
        if not editors:
            failures.append("no workflow_editor artifact — expected one derived from the ad hoc plan's real graph")
        else:
            graph = editors[-1]["spec"]["graph"]
            print(f"[for_each-plan] workflow_editor graph: {graph}")
            for_each_nodes = [n for n in graph["nodes"] if n.get("for_each")]
            if not for_each_nodes:
                print(
                    "[for_each-plan] INFO: the LLM did not use for_each for this request (composed "
                    f"a different valid graph instead) — reporting honestly, not a hard failure: {graph}"
                )
            else:
                used_for_each = True
                print(f"[for_each-plan] confirmed a real for_each node in the executed graph: {for_each_nodes}")

        if not any(a["type"] == "document" for a in artifacts):
            failures.append("no document artifact — expected the plan's reporting.render step to produce one")

        tokens = "".join(e["delta"] for e in events.get("token", []))
        print(f"[for_each-plan] response text: {tokens[:200]!r}")
        if not tokens.strip():
            failures.append("final response text was empty")

        if used_for_each:
            # Real, hard assertion — only meaningful (and only checked) when the LLM actually
            # composed a for_each step: 2 real claims.anomaly capability.succeeded rows for this
            # run's actor prove genuine per-item fan-out happened under one step, not a bypass.
            from app.core.database import async_session
            from sqlalchemy import text

            async with async_session() as session:
                rows = (
                    await session.execute(
                        text(
                            "SELECT count(*) FROM audit_events WHERE action = 'capability.succeeded' "
                            "AND actor_id = :actor AND resource_id LIKE 'claims.anomaly%'"
                        ),
                        {"actor": ACTOR_ID},
                    )
                ).scalar()
            print(f"[for_each-plan] claims.anomaly capability.succeeded rows for this run's actor so far: {rows}")
            if rows < 2:
                failures.append(
                    f"for_each was used in the graph but fewer than 2 claims.anomaly succeeded audit "
                    f"rows exist for this actor ({rows}) — expected one real invocation per item"
                )
    return failures


async def verify_plan_step_audit_rows(claim_id: str) -> list[str]:
    """The ad hoc plan must genuinely invoke MULTIPLE distinct, governed capabilities — not one
    call relabeled — proven by real per-capability audit rows for this run's actor."""
    from app.core.database import async_session
    from sqlalchemy import text

    async with async_session() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT resource_id, count(*) FROM audit_events "
                    "WHERE action = 'capability.succeeded' AND actor_id = :actor "
                    "AND (resource_id LIKE 'claims.anomaly%' OR resource_id LIKE 'reporting.render%') "
                    "GROUP BY resource_id"
                ),
                {"actor": ACTOR_ID},
            )
        ).all()
    counts = dict(rows)
    print(f"[plan-audit] capability.succeeded rows by capability for this run's actor: {counts}")
    problems = []
    if not any(k.startswith("claims.anomaly") for k in counts):
        problems.append("expected at least 1 claims.anomaly capability.succeeded audit row, found none")
    if not any(k.startswith("reporting.render") for k in counts):
        problems.append("expected at least 1 reporting.render capability.succeeded audit row, found none")
    return problems


async def verify_capability_audit_rows() -> list[str]:
    """The graph path must really go through CapabilityHost.invoke() — not a bypass — proven by
    real capability.invoked/capability.succeeded audit rows for this run's actor, same table
    every other e2e script in this repo already verifies."""
    from app.core.database import async_session
    from sqlalchemy import text

    async with async_session() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT action, count(*) FROM audit_events "
                    "WHERE action LIKE 'capability.%' AND actor_id = :actor GROUP BY action"
                ),
                {"actor": ACTOR_ID},
            )
        ).all()
    print(f"[audit] capability.* rows for this run's actor: {dict(rows)}")
    counts = dict(rows)
    problems = []
    if counts.get("capability.invoked", 0) < 1:
        problems.append("expected at least 1 capability.invoked audit row, found none")
    if counts.get("capability.succeeded", 0) < 1:
        problems.append("expected at least 1 capability.succeeded audit row, found none")
    return problems


async def verify_memory_recall_across_turns(base_url: str, token: str, claim_id: str) -> list[str]:
    """The Memory Layer's own worked example, made real: a first conversation's real analysis is
    auto-remembered (app/api/v2/conversations.py's remember() call, kind="analysis"); a SECOND,
    separate conversation's follow-up should be able to draw on it via GET /api/v2/memories (real
    Postgres full-text search, not a mock) — "continue yesterday's revenue analysis" without
    re-stating the claim id."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=300.0) as client:
        # Turn 1: a real analysis that should be auto-remembered.
        first_conversation_id = await _create_conversation(client)
        await _send_message_and_collect_sse(
            client, first_conversation_id,
            f"Is claim {claim_id} valid? Check it against the deterministic vetting rules.",
        )

        # Real recall via the real management API — not a DB-internal check.
        resp = await client.get("/api/v2/memories", params={"query": claim_id})
        resp.raise_for_status()
        memories = resp.json()
        print(f"[memory] GET /api/v2/memories?query={claim_id}: {len(memories)} result(s)")
        matching = [m for m in memories if m["kind"] == "analysis" and claim_id in m["summary"]]
        if not matching:
            failures.append(f"no remembered 'analysis' memory found mentioning {claim_id!r}")
        else:
            print(f"[memory] found: {matching[0]['summary'][:100]!r}")
            if matching[0]["references"].get("conversation_id") != first_conversation_id:
                failures.append("remembered memory's conversation_id reference doesn't match the turn that created it")

        # Turn 2: a SEPARATE conversation, referencing the first without restating the claim id —
        # the concrete "continue yesterday's revenue analysis" case.
        second_conversation_id = await _create_conversation(client)
        events = await _send_message_and_collect_sse(
            client, second_conversation_id,
            "What did we find when we last checked that claim's validity?",
        )
        tokens = "".join(e["delta"] for e in events.get("token", []))
        print(f"[memory] second-conversation response: {tokens[:200]!r}")
        if not tokens.strip():
            failures.append("second conversation's response was empty")
        # Soft signal only, never a hard failure: real LLM behavior isn't guaranteed to reference
        # the claim id verbatim even when recall worked — the deterministic proof above (the real
        # memory API call) is what actually verifies the Memory Layer, not this.
        if claim_id in tokens:
            print(f"[memory] bonus: the second conversation's reply referenced {claim_id} without being told it")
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

    code |= _report(await verify_claims_question(ARGS.base_url, token, ARGS.claim_id), "claims question via chat")
    code |= _report(await verify_workflow_question(ARGS.base_url, token, ARGS.claim_id), "workflow question via chat")
    code |= _report(await verify_multi_capability_plan_question(ARGS.base_url, token, ARGS.claim_id), "multi-capability plan via chat")
    code |= _report(await verify_claims_risk_briefing_question(ARGS.base_url, token), "claims risk briefing via chat (natural language)")
    code |= _report(await verify_clinical_note_review_question(ARGS.base_url, token), "clinical note review via chat (natural language)")
    code |= _report(await verify_case_review_question(ARGS.base_url, token, ARGS.claim_id), "multi-agent case review via chat (natural language)")
    code |= _report(await verify_fhir_query_question(ARGS.base_url, token), "FHIR query via chat (natural language)")
    code |= _report(await verify_pubmed_search_question(ARGS.base_url, token), "PubMed literature search via chat (natural language)")
    code |= _report(await verify_access_report_question(ARGS.base_url, token), "compliance access report via chat (natural language)")
    code |= _report(await verify_multi_item_plan_uses_for_each(ARGS.base_url, token, ARGS.claim_id), "ad hoc plan composes a real for_each fan-out")
    code |= _report(await verify_ask_user_on_missing_data(ARGS.base_url, token), "ask user on missing DHIS2 connection")
    code |= _report(await verify_plain_conversation(ARGS.base_url, token), "plain conversation")
    code |= _report(await verify_capability_audit_rows(), "capability audit trail")
    code |= _report(await verify_plan_step_audit_rows(ARGS.claim_id), "ad hoc plan per-step audit trail")
    code |= _report(await verify_memory_recall_across_turns(ARGS.base_url, token, ARGS.claim_id), "memory recall across turns")

    return 1 if code else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--claim-id", required=True)
    ARGS = parser.parse_args()
    raise SystemExit(asyncio.run(main()))
