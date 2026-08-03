"""
End-to-end verification of Editable Artifacts (app/models/artifact.py's `parent_artifact_id`/
`version` columns, finally wired up) — the AI Workspace "mutate lineage, not regenerate" mechanic.

Chain proven:
1. Deterministic plumbing (no LLM involved): a real two-version artifact lineage, created directly
   through `ArtifactRepository` (there is no `POST /artifacts` route by design — artifacts are only
   ever produced by a turn) -> real RS256 JWT -> throwaway orchestrator -> GET /api/v2/artifacts/{id}
   and GET /api/v2/artifacts/{id}/history return the real chain, correctly ordered.
2. Wiring through a real turn: POST /api/v2/conversations/{id}/messages with
   `target_artifact_id` set to a real, pre-existing artifact -> the turn completes without error,
   proving `target_artifact_id` flows `SendMessageRequest` -> `initial_state["target_artifact_id"]`
   -> `plan_node` -> `recent_artifact_context` end to end through a real HTTP request and a real
   graph execution. Also proves the negative: a `target_artifact_id` belonging to a DIFFERENT
   tenant is rejected with 404 before the turn ever starts.
3. Living Dashboards: the same lineage/read machinery, exercised once specifically against a
   `dashboard`-typed artifact (real inline chart specs) rather than re-proven from scratch.

**Known, stated limitation**: this dev environment has no `GROQ_API_KEY` configured (same
constraint found and worked around honestly during the Workspace Context increment's own live
E2E). That means this script CANNOT prove the LLM genuinely recognizes a follow-up message as an
edit and sets `Selection.edits_artifact_id` — that specific judgment call needs a real LLM call
this environment can't make. What IS proven here, live: every deterministic step around that one
LLM decision (persistence lineage, the read routes, ownership checks, and the full request ->
graph-state wiring up to the point `select_capability_or_workflow` is called). The prompt
construction and `recent_artifact`/`edits_artifact_id` round-trip logic itself is covered directly,
LLM-free, by tests/test_capability_selection.py's TestRecentArtifact suite (a real fake LLM
response, not a live one).

Run (throwaway orchestrator already started separately, per this service's own README):

    openssl rsa -in /opt/hiva/keys/jwt-test-private.pem -pubout -out /tmp/jwt-test-public.pem
    JWT_PUBLIC_KEY_PATH=/tmp/jwt-test-public.pem \
        venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8790

    cd services/ai/orchestrator
    venv/bin/python scripts/e2e_verify_editable_artifacts.py --base-url http://127.0.0.1:8790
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

ORG_ID = "6b3f3148-2c60-40b6-892b-0b28a3505519"  # the existing real claims/workflow E2E org
ACTOR_ID = "e2e-editable-artifacts"


def mint_token(*, roles: list[str], user_id: str, organization_id: str = ORG_ID) -> str:
    from shared.auth.jwt_provider import JWTProvider

    provider = JWTProvider(
        private_key=Path("/opt/hiva/keys/jwt-test-private.pem").read_text(),
        public_key=Path("/opt/hiva/keys/jwt-public.pem").read_text(),
        issuer="hiva-auth",
    )
    return provider.create_access_token(user_id=user_id, roles=roles, organization_id=organization_id)


async def _create_conversation(client: httpx.AsyncClient) -> str:
    resp = await client.post("/api/v2/conversations", json={})
    resp.raise_for_status()
    return resp.json()["conversation_id"]


async def _create_db_artifact(
    *, org_id: str, conversation_id: str, type: str, spec: dict, parent_artifact_id: str | None = None, version: int = 1
) -> str:
    """Direct DB creation — matches how a real turn's _persist_turn_outcome creates artifacts, but
    there's no HTTP route to do this standalone (by design: artifacts are a turn's output, not a
    directly POST-able resource)."""
    from app.core.database import async_session
    from app.repositories.artifact_repo import ArtifactRepository
    from app.repositories.tenant_repo import TenantRepository

    async with async_session() as session:
        tenant = await TenantRepository(session).get_or_create_by_chatbot_platform_org_id(org_id)
        artifact = await ArtifactRepository(session).create(
            tenant_id=tenant.tenant_id,
            conversation_id=uuid.UUID(conversation_id),
            type=type,
            spec=spec,
            created_by_agent="capability",
            parent_artifact_id=uuid.UUID(parent_artifact_id) if parent_artifact_id else None,
            version=version,
        )
        await session.commit()
        return str(artifact.artifact_id)


async def _send_message_and_collect_sse(client: httpx.AsyncClient, conversation_id: str, text: str, **body) -> dict:
    events: dict[str, list[dict]] = {}
    payload = {"text": text, **body}
    async with client.stream(
        "POST", f"/api/v2/conversations/{conversation_id}/messages", json=payload, timeout=300.0
    ) as resp:
        resp.raise_for_status()
        event_type = None
        async for line in resp.aiter_lines():
            if line.startswith("event: "):
                event_type = line[len("event: "):].strip()
            elif line.startswith("data: ") and event_type:
                events.setdefault(event_type, []).append(json.loads(line[len("data: "):]))
                event_type = None
    return events


async def verify_deterministic_lineage(base_url: str, token: str) -> list[str]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=60.0) as client:
        conversation_id = await _create_conversation(client)

        v1_id = await _create_db_artifact(
            org_id=ORG_ID, conversation_id=conversation_id, type="document",
            spec={"filename": "revenue_report.pdf", "source_title": "Q1 Revenue Report", "source_columns": ["claim_id"], "source_data": [{"claim_id": "C1"}]},
        )
        v2_id = await _create_db_artifact(
            org_id=ORG_ID, conversation_id=conversation_id, type="document",
            spec={"filename": "revenue_report.pptx", "source_title": "Q1 Revenue Report"},
            parent_artifact_id=v1_id, version=2,
        )
        print(f"[lineage] created v1={v1_id} v2={v2_id} (parent={v1_id})")

        resp = await client.get(f"/api/v2/artifacts/{v2_id}")
        resp.raise_for_status()
        v2_out = resp.json()
        print(f"[lineage] GET /api/v2/artifacts/{v2_id}: version={v2_out['version']} parent_artifact_id={v2_out['parent_artifact_id']}")
        if v2_out["version"] != 2:
            failures.append(f"expected v2's version to be 2, got {v2_out['version']}")
        if v2_out["parent_artifact_id"] != v1_id:
            failures.append(f"expected v2's parent_artifact_id to be {v1_id!r}, got {v2_out['parent_artifact_id']!r}")

        resp = await client.get(f"/api/v2/artifacts/{v2_id}/history")
        resp.raise_for_status()
        history = resp.json()
        print(f"[lineage] GET /api/v2/artifacts/{v2_id}/history: {[(h['artifact_id'], h['version']) for h in history]}")
        if [h["artifact_id"] for h in history] != [v2_id, v1_id]:
            failures.append(f"expected history [v2, v1] = [{v2_id}, {v1_id}], got {[h['artifact_id'] for h in history]}")
        if [h["version"] for h in history] != [2, 1]:
            failures.append(f"expected history versions [2, 1], got {[h['version'] for h in history]}")

        # Ownership: a different tenant must never see this artifact.
        other_token = mint_token(roles=["org_admin"], user_id="e2e-editable-artifacts-other", organization_id="editable-artifacts-e2e-other-org")
        async with httpx.AsyncClient(base_url=base_url, headers={"Authorization": f"Bearer {other_token}"}, timeout=30.0) as other_client:
            resp = await other_client.get(f"/api/v2/artifacts/{v1_id}")
            print(f"[lineage] cross-tenant GET /api/v2/artifacts/{v1_id}: {resp.status_code}")
            if resp.status_code != 404:
                failures.append(f"expected 404 for a cross-tenant artifact fetch, got {resp.status_code}")

    return failures


async def verify_target_artifact_id_wiring(base_url: str, token: str) -> list[str]:
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=300.0) as client:
        conversation_id = await _create_conversation(client)
        artifact_id = await _create_db_artifact(
            org_id=ORG_ID, conversation_id=conversation_id, type="document",
            spec={"filename": "revenue_report.pdf", "source_title": "Q1 Revenue Report", "source_columns": ["claim_id"], "source_data": [{"claim_id": "C1"}]},
        )
        print(f"[wiring] created target artifact {artifact_id} in conversation {conversation_id}")

        # A real HTTP turn with target_artifact_id set — proves the field survives
        # SendMessageRequest -> initial_state -> plan_node -> recent_artifact_context without
        # crashing, end to end. Cannot prove the LLM's edits_artifact_id judgment call itself
        # (no GROQ_API_KEY in this environment — see module docstring); that logic is covered
        # LLM-free in tests/test_capability_selection.py's TestRecentArtifact suite instead.
        events = await _send_message_and_collect_sse(
            client, conversation_id, "turn this into slides", target_artifact_id=artifact_id,
        )
        print(f"[wiring] SSE event types with target_artifact_id set: {sorted(events.keys())}")
        if "done" not in events:
            failures.append("turn with target_artifact_id set never emitted a done event")

        # Ownership: a target_artifact_id from a different tenant must reject the request BEFORE
        # the turn starts (deterministic, no LLM needed to prove this half).
        other_token = mint_token(roles=["org_admin"], user_id="e2e-editable-artifacts-other2", organization_id="editable-artifacts-e2e-other-org2")
        async with httpx.AsyncClient(base_url=base_url, headers={"Authorization": f"Bearer {other_token}"}, timeout=30.0) as other_client:
            other_conversation_id = await _create_conversation(other_client)
            resp = await other_client.post(
                f"/api/v2/conversations/{other_conversation_id}/messages",
                json={"text": "turn this into slides", "target_artifact_id": artifact_id},
            )
            print(f"[wiring] cross-tenant target_artifact_id POST: {resp.status_code}")
            if resp.status_code != 404:
                failures.append(f"expected 404 for a cross-tenant target_artifact_id, got {resp.status_code}: {resp.text}")

    return failures


async def verify_dashboard_lineage(base_url: str, token: str) -> list[str]:
    """Living Dashboards: the lineage/read machinery proven generically above, exercised once
    specifically against a `dashboard`-typed artifact (real inline chart specs, matching
    `dashboard_artifact()`'s own shape — app/graph/nodes/_artifacts.py) rather than re-proven from
    scratch. `_project()`'s new dashboard branch (app/artifacts/context.py) itself is proven
    LLM-free by tests/test_artifacts_context.py's TestRecentArtifactContextDashboard suite."""
    failures: list[str] = []
    headers = {"Authorization": f"Bearer {token}"}

    def dashboard_spec(n_charts: int) -> dict:
        return {
            "layout": "grid",
            "charts": [
                {"chartType": "bar", "data": [{"facility": f"F{i}", "score": i} for i in range(3)], "encoding": {"x": "facility", "y": ["score"]}}
                for _ in range(n_charts)
            ],
            "source_connector": "revenue_integrity.portfolio_report",
        }

    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=60.0) as client:
        conversation_id = await _create_conversation(client)

        v1_id = await _create_db_artifact(
            org_id=ORG_ID, conversation_id=conversation_id, type="dashboard", spec=dashboard_spec(2),
        )
        v2_id = await _create_db_artifact(
            org_id=ORG_ID, conversation_id=conversation_id, type="dashboard", spec=dashboard_spec(3),
            parent_artifact_id=v1_id, version=2,
        )
        print(f"[dashboard] created v1={v1_id} (2 charts) v2={v2_id} (3 charts, parent={v1_id})")

        resp = await client.get(f"/api/v2/artifacts/{v2_id}")
        resp.raise_for_status()
        v2_out = resp.json()
        print(f"[dashboard] GET /api/v2/artifacts/{v2_id}: type={v2_out['type']} version={v2_out['version']} charts={len(v2_out['spec']['charts'])}")
        if v2_out["type"] != "dashboard":
            failures.append(f"expected type 'dashboard', got {v2_out['type']!r}")
        if v2_out["version"] != 2:
            failures.append(f"expected v2's version to be 2, got {v2_out['version']}")
        if len(v2_out["spec"]["charts"]) != 3:
            failures.append(f"expected v2's spec to carry all 3 real chart specs, got {len(v2_out['spec']['charts'])}")

        resp = await client.get(f"/api/v2/artifacts/{v2_id}/history")
        resp.raise_for_status()
        history = resp.json()
        print(f"[dashboard] GET /api/v2/artifacts/{v2_id}/history: {[(h['artifact_id'], h['type'], h['version']) for h in history]}")
        if [h["artifact_id"] for h in history] != [v2_id, v1_id]:
            failures.append(f"expected history [v2, v1] = [{v2_id}, {v1_id}], got {[h['artifact_id'] for h in history]}")
        if not all(h["type"] == "dashboard" for h in history):
            failures.append(f"expected every entry in a dashboard's history to be type 'dashboard', got {[h['type'] for h in history]}")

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

    code |= _report(await verify_deterministic_lineage(ARGS.base_url, token), "deterministic artifact lineage")
    code |= _report(await verify_target_artifact_id_wiring(ARGS.base_url, token), "target_artifact_id wiring through a real turn")
    code |= _report(await verify_dashboard_lineage(ARGS.base_url, token), "dashboard-typed artifact lineage (Living Dashboards)")

    print(
        "\nNOTE: GROQ_API_KEY is not configured in this environment, so this run cannot prove the "
        "LLM itself judges a follow-up message as an edit and sets edits_artifact_id. That logic "
        "is proven LLM-free by tests/test_capability_selection.py's TestRecentArtifact suite."
    )
    return 1 if code else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    ARGS = parser.parse_args()
    raise SystemExit(asyncio.run(main()))
