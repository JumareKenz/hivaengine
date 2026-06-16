"""Tests for the public ask gateway (/api/public/ask/*).

Covers:
  - Tenant listing (filter + Cache-Control header)
  - General-mode query with mocked LLM
  - Scoped-mode query with mocked RAG pipeline
  - Clinical deflection (no LLM call)
  - Rate limiter trip
  - Session continuity
  - Health endpoint
  - is_public_facing migration effect on Organization schema
"""

import uuid
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio

from app.models.chatbot import Chatbot, ChatbotStatus
from app.models.organization import Organization


# ── Helpers ─────────────────────────────────────────────────────────────────

async def _seed_org(db_session, *, is_public: bool, is_active: bool = True,
                    state_code: str = "ZAM", name: str = "Zamfara Health",
                    slug: str = "zamfara-health") -> Organization:
    org = Organization(
        id=uuid.uuid4(),
        name=name, slug=slug, state_code=state_code,
        contact_email="ops@example.test",
        is_active=is_active, is_public_facing=is_public,
    )
    db_session.add(org)
    await db_session.commit()
    await db_session.refresh(org)
    return org


async def _seed_chatbot(db_session, org: Organization,
                        status: ChatbotStatus = ChatbotStatus.ACTIVE) -> Chatbot:
    cb = Chatbot(
        id=uuid.uuid4(),
        organization_id=org.id,
        name=f"{org.name} Bot",
        slug=f"{org.slug}-bot",
        status=status,
    )
    db_session.add(cb)
    await db_session.commit()
    await db_session.refresh(cb)
    return cb


# ── /tenants ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_tenants_returns_only_public_active(client, db_session):
    await _seed_org(db_session, is_public=True,  slug="pub-a",
                    name="Agency A", state_code="AA")
    await _seed_org(db_session, is_public=False, slug="priv-b",
                    name="Private B", state_code="BB")
    await _seed_org(db_session, is_public=True,  is_active=False,
                    slug="inactive-c", name="Inactive C", state_code="CC")

    resp = await client.get("/api/public/ask/tenants")
    assert resp.status_code == 200
    codes = [t["code"] for t in resp.json()]
    assert codes == ["pub-a"]
    assert resp.headers.get("cache-control") == "public, max-age=300"


# ── /query — general mode ───────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_query_general_mode(client, mock_llm):
    mock_llm.return_value = "HIVA is a healthcare AI platform."
    resp = await client.post(
        "/api/public/ask/query",
        json={"query": "What is HIVA?"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "general"
    assert body["tenant_code"] is None
    assert body["session_id"]
    assert "HIVA" in body["answer"]
    mock_llm.assert_awaited()


@pytest.mark.asyncio
async def test_query_general_session_continuity(client, mock_llm):
    mock_llm.return_value = "First answer."
    r1 = await client.post(
        "/api/public/ask/query", json={"query": "what is HIVA"},
    )
    sid = r1.json()["session_id"]

    mock_llm.return_value = "Second answer referencing context."
    r2 = await client.post(
        "/api/public/ask/query",
        json={"query": "who builds it?", "session_id": sid},
    )
    assert r2.status_code == 200
    assert r2.json()["session_id"] == sid

    # The second LLM call should have seen the first-turn history
    last_call_messages = mock_llm.await_args.kwargs.get("messages") \
        or mock_llm.await_args.args[0]
    user_msgs = [m for m in last_call_messages if m["role"] == "user"]
    assert len(user_msgs) >= 2, "history from turn 1 should be forwarded"


# ── /query — scoped mode ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_query_scoped_mode_public_tenant(client, db_session):
    org = await _seed_org(db_session, is_public=True, slug="zam-pub")
    await _seed_chatbot(db_session, org)

    fake_rag = type("R", (), {})()
    fake_rag.answer = "Scoped answer from tenant docs."
    fake_rag.citations = []
    fake_rag.confidence_level = "HIGH"
    fake_rag.confidence_score = 0.9
    fake_rag.is_grounded = True
    fake_rag.retrieval_time_ms = 10
    fake_rag.generation_time_ms = 20
    fake_rag.agent_data = None

    with patch(
        "app.services.public_ask_service.query_chatbot",
        new=AsyncMock(return_value=fake_rag),
    ) as qc:
        resp = await client.post(
            "/api/public/ask/query",
            json={"query": "How do I enrol?", "tenant_code": "zam-pub"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "scoped"
    assert body["tenant_code"] == "zam-pub"
    assert body["answer"].startswith("Scoped answer")

    # session_id and redis MUST be None — agentic path must not fire publicly
    _, kwargs = qc.await_args.args, qc.await_args.kwargs
    assert kwargs.get("session_id") is None
    assert kwargs.get("redis") is None


@pytest.mark.asyncio
async def test_query_scoped_mode_private_tenant_returns_404(client, db_session):
    await _seed_org(db_session, is_public=False, slug="priv-tenant")
    resp = await client.post(
        "/api/public/ask/query",
        json={"query": "anything", "tenant_code": "priv-tenant"},
    )
    assert resp.status_code == 404


# ── Clinical deflection ─────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_query_clinical_deflection(client, mock_llm):
    resp = await client.post(
        "/api/public/ask/query",
        json={"query": "my patient has fever 39C and BP 90/60 pulse 120"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "clinical_deflect"
    assert "clinical" in body["answer"].lower() or "WhatsApp" in body["answer"]
    mock_llm.assert_not_awaited()  # no LLM cost on deflected traffic


# ── Rate limiting ───────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_rate_limit_trips_after_threshold(client, mock_llm):
    from app.services.public_rate_limiter import RateLimitDecision
    call_count = {"n": 0}

    async def fake_check(ip):
        call_count["n"] += 1
        return RateLimitDecision(
            allowed=call_count["n"] <= 2,
            reason=None if call_count["n"] <= 2 else "per_minute",
            minute_count=call_count["n"], day_count=call_count["n"],
        )

    with patch(
        "app.api.public.ask.check_and_increment", new=fake_check,
    ):
        ok = await client.post(
            "/api/public/ask/query", json={"query": "q1"},
        )
        ok2 = await client.post(
            "/api/public/ask/query", json={"query": "q2"},
        )
        blocked = await client.post(
            "/api/public/ask/query", json={"query": "q3"},
        )
    assert ok.status_code == 200
    assert ok2.status_code == 200
    assert blocked.status_code == 429
    assert blocked.headers.get("retry-after") == "60"


# ── Health ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_health_returns_degraded_without_redis(client):
    resp = await client.get("/api/public/ask/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] in ("ok", "degraded")
    assert body["mode"] == "public-gateway"


# ── is_public_facing column ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_organization_defaults_to_not_public(db_session):
    org = Organization(
        name="Default Org", slug="default-org", state_code="DD",
        contact_email="x@y.z",
    )
    db_session.add(org)
    await db_session.commit()
    await db_session.refresh(org)
    assert org.is_public_facing is False
