"""
Evaluation Framework: Replay Engine + Evaluation Runner + Metrics, built on top of
[[planner-observability]]'s `execution_trace` (app/graph/nodes/trace.py).

Reality check this script is honest about (queried the live dev DB before designing this): there
are a handful of real traces today, not thousands, and there is exactly one planner version — no
"Planner V2" exists yet to compare against. This tool is sized to what's real (however many traces
exist right now) and built so it scales to more traces and a real second planner version the
moment either exists, without faking either. Replaying the current planner against itself is still
a real, useful result: near-zero deltas prove the harness itself is accurate, before it's ever
asked to catch a real regression.

Pipeline: fetch_baseline_traces -> replay_trace (real graph, real LLM calls, real audit trail —
NOT a mock) -> diff_trace -> aggregate_metrics -> a printed report + a timestamped JSON file under
scripts/replay_reports/. Deliberately NOT a new DB table: a versioned "Planner Benchmark" history
is only meaningful once this has run more than a few times or a second planner version exists to
score against — building that schema now would be exactly the "abstraction before a second real
case exists" mistake this project has repeatedly avoided elsewhere.

A replay never carries the original bearer_token (execution_trace never persists one — a real
security boundary, not an oversight): a capability that genuinely needs one (PDF/PPTX rendering,
DHIS2) will honestly fail on replay, reported as such, not silently faked as a success.

Run (real LLM provider credentials required — same gotcha as scripts/e2e_verify_*.py):

    cd services/ai/orchestrator
    OPENROUTER_API_KEY=... OPENROUTER_BASE_URL=... OPENROUTER_MODEL=... \\
        venv/bin/python scripts/replay_and_evaluate.py --limit 20
"""

import argparse
import asyncio
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.core.bootstrap  # noqa: F401
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import text

_DEFAULT_ROLES_FALLBACK = ["org_admin"]
"""Roles are never persisted per-conversation (they come from the JWT per-request, not storage) —
a trace captured before this increment's tenant_id/user_id/roles addition has no real roles to
recover. Falls back to this project's own established E2E-fixture convention rather than guessing
something narrower that might make an otherwise-replayable trace spuriously unreplayable. Traces
captured going forward always carry their real roles — this fallback only ever fires for the
handful of pre-existing ones."""


async def fetch_baseline_traces(limit: int) -> list[dict]:
    """Real query against the live DB — no fixture, no mock. Prefers the trace's own self-
    contained tenant_id/user_id/roles (every trace captured after this increment has them); falls
    back to joining conversations/tenants for the handful of traces captured before it existed."""
    from app.core.database import async_session

    async with async_session() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT m.execution_trace, c.user_id AS conv_user_id, "
                    "t.chatbot_platform_org_id AS conv_external_tenant_id "
                    "FROM messages m "
                    "JOIN conversations c ON c.conversation_id = m.conversation_id "
                    "LEFT JOIN tenants t ON t.tenant_id = c.tenant_id "
                    "WHERE m.role = 'assistant' AND m.execution_trace IS NOT NULL "
                    "ORDER BY m.created_at DESC LIMIT :limit"
                ),
                {"limit": limit},
            )
        ).all()

    baselines = []
    for execution_trace, conv_user_id, conv_external_tenant_id in rows:
        tenant_id = execution_trace.get("tenant_id") or conv_external_tenant_id
        user_id = execution_trace.get("user_id") or conv_user_id
        roles = execution_trace.get("roles") or _DEFAULT_ROLES_FALLBACK
        baselines.append(
            {
                "goal": execution_trace.get("goal", ""),
                "tenant_id": tenant_id,
                "user_id": user_id,
                "roles": roles,
                "identity_source": "trace" if execution_trace.get("tenant_id") else "fallback",
                "replan_rounds": execution_trace.get("replan_rounds", 0),
                "capabilities_invoked": execution_trace.get("capabilities_invoked", 0),
                "total_tokens": execution_trace.get("total_tokens", 0),
                "total_latency_ms": execution_trace.get("total_latency_ms"),
                "success": execution_trace.get("success"),
            }
        )
    return baselines


async def replay_trace(baseline: dict) -> dict | None:
    """Runs the goal through the REAL compiled graph, in-process — real LLM calls, real capability
    invocations, real audit rows, exactly like a live conversational turn. Returns the fresh
    execution_trace, or None if the tenant can't be resolved (reported as unreplayable by the
    caller, never silently skipped without a trace)."""
    from app.core.database import async_session
    from app.core.graph_state import GraphState, TurnInput, UserContext
    from app.graph.build import build_graph
    from app.repositories.tenant_repo import TenantRepository

    if not baseline.get("tenant_id"):
        return None

    async with async_session() as session:
        # Read-only on purpose (get_by_..., not get_or_create_...) — a replay must never bring a
        # tenant into existence as a side effect.
        tenant = await TenantRepository(session).get_by_chatbot_platform_org_id(baseline["tenant_id"])
    if tenant is None:
        return None

    initial_state: GraphState = {
        "conversation_id": f"replay-{uuid.uuid4()}",
        "tenant_id": str(tenant.tenant_id),
        "user": UserContext(
            user_id=baseline["user_id"] or "unknown", tenant_id=baseline["tenant_id"],
            roles=baseline["roles"], bearer_token=None,
        ),
        "turn_input": TurnInput(text=baseline["goal"]),
        "intent": None,
        "plan": None,
        "routing_decision": None,
        "agent_outputs": {},
        "tool_calls": [],
        "artifacts": [],
        "reasoning_trace": [],
        "approval": None,
        "final_response": None,
        "error": None,
        "replan_count": 0,
        "replan_context": None,
        "replan_decision": None,
        "turn_started_at": datetime.now(timezone.utc),
        "plan_history": [],
        "observe_log": [],
        "llm_calls": [],
    }

    graph = build_graph(MemorySaver())
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}
    async for _ in graph.astream(initial_state, config=config, stream_mode="updates"):
        pass
    state = await graph.aget_state(config)
    return (state.values or {}).get("execution_trace")


def diff_trace(baseline: dict, replay: dict) -> dict:
    """The exact five measures named in the roadmap this closes: fewer replans, lower latency,
    fewer tool calls, lower token usage, higher completion rate — as real deltas between two real
    traces, never estimated."""
    return {
        "goal": baseline["goal"],
        "replan_rounds_delta": replay.get("replan_rounds", 0) - baseline.get("replan_rounds", 0),
        "capabilities_invoked_delta": replay.get("capabilities_invoked", 0) - baseline.get("capabilities_invoked", 0),
        "total_tokens_delta": replay.get("total_tokens", 0) - baseline.get("total_tokens", 0),
        "total_latency_ms_delta": (replay.get("total_latency_ms") or 0) - (baseline.get("total_latency_ms") or 0),
        "baseline_success": baseline.get("success"),
        "replay_success": replay.get("success"),
        "success_changed": baseline.get("success") != replay.get("success"),
    }


def aggregate_metrics(diffs: list[dict]) -> dict:
    n = len(diffs)
    if n == 0:
        return {"count": 0}

    def _mean(key: str) -> float:
        return sum(d[key] for d in diffs) / n

    regressions = sum(1 for d in diffs if d["success_changed"] and d["baseline_success"] and not d["replay_success"])
    improvements = sum(1 for d in diffs if d["success_changed"] and not d["baseline_success"] and d["replay_success"])
    return {
        "count": n,
        "mean_replan_rounds_delta": _mean("replan_rounds_delta"),
        "mean_capabilities_invoked_delta": _mean("capabilities_invoked_delta"),
        "mean_total_tokens_delta": _mean("total_tokens_delta"),
        "mean_total_latency_ms_delta": _mean("total_latency_ms_delta"),
        "baseline_completion_rate": sum(1 for d in diffs if d["baseline_success"]) / n,
        "replay_completion_rate": sum(1 for d in diffs if d["replay_success"]) / n,
        "regressions": regressions,
        "improvements": improvements,
        "unchanged": n - regressions - improvements,
    }


async def main(limit: int) -> int:
    baselines = await fetch_baseline_traces(limit)
    print(f"Fetched {len(baselines)} baseline trace(s).")
    if not baselines:
        print("Nothing to replay.")
        return 0

    diffs: list[dict] = []
    unreplayable: list[str] = []
    for baseline in baselines:
        replay = await replay_trace(baseline)
        if replay is None:
            unreplayable.append(baseline["goal"])
            print(f"[unreplayable] {baseline['goal'][:70]!r} — tenant could not be resolved")
            continue
        d = diff_trace(baseline, replay)
        diffs.append(d)
        print(
            f"[replayed] {baseline['goal'][:60]!r} -> "
            f"replan_delta={d['replan_rounds_delta']} tokens_delta={d['total_tokens_delta']} "
            f"latency_delta={d['total_latency_ms_delta']}ms success={d['replay_success']}"
        )

    metrics = aggregate_metrics(diffs)
    print("\n" + json.dumps(metrics, indent=2))

    report_dir = Path(__file__).parent / "replay_reports"
    report_dir.mkdir(exist_ok=True)
    report_path = report_dir / f"replay_report_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json"
    report_path.write_text(
        json.dumps(
            {"baselines": baselines, "diffs": diffs, "metrics": metrics, "unreplayable": unreplayable},
            indent=2, default=str,
        )
    )
    print(f"\nReport written to {report_path}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=20)
    ARGS = parser.parse_args()
    raise SystemExit(asyncio.run(main(ARGS.limit)))
