"""
Real end-to-end exercise of ReportingConnector against an actual local HTTP server standing in
for admin_chat's POST /api/v1/portal/notifications/email — not mocked transport — mirroring
tests/test_rest_api_connector.py's pattern. Only the LLM planning call is faked (no LLM provider
is configured in this dev environment).
"""

import asyncio
import json
import threading

import pytest
import uvicorn
from fastapi import FastAPI, HTTPException, Header

from app.tools.connectors.base import ConnectorContext
from app.tools.connectors.credential_resolver import ResolvedConnection
from app.tools.connectors.reporting import NotificationPlan, ReportingConnector
from app.tools.internal.admin_chat_client import AdminChatClient


@pytest.fixture(scope="module")
def fake_admin_chat_server():
    app = FastAPI()

    @app.post("/api/v1/portal/notifications/email")
    async def send_email(body: dict, x_api_key: str = Header(None)):
        if x_api_key != "valid-key":
            raise HTTPException(status_code=401, detail="invalid api key")
        if body.get("subject") == "trigger-failure":
            return {"success": False, "error": "upstream email provider rejected the request"}
        return {"success": True, "error": None}

    config = uvicorn.Config(app, host="127.0.0.1", port=8972, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    async def wait_ready():
        for _ in range(100):
            if server.started:
                return
            await asyncio.sleep(0.02)
        raise RuntimeError("fake admin_chat server did not start")

    asyncio.run(wait_ready())
    yield "http://127.0.0.1:8972"
    server.should_exit = True
    thread.join(timeout=5)


class _FakeCredentialResolver:
    def __init__(self, config: dict, secret: str | None = None) -> None:
        self._resolved = ResolvedConnection(secret=secret, config=config)

    async def resolve(self, tenant_id: str) -> ResolvedConnection:
        return self._resolved


class _FakeRouter:
    def __init__(self, plan: dict | None = None, error: Exception | None = None) -> None:
        self._plan = plan
        self._error = error

    async def chat(self, messages, task, temperature=0.0):
        if self._error:
            raise self._error
        return json.dumps(self._plan)


def _connector(fake_admin_chat_server, *, secret="valid-key", config=None) -> ReportingConnector:
    connector = ReportingConnector(
        credential_resolver=_FakeCredentialResolver(config=config or {}, secret=secret)
    )
    connector._client = AdminChatClient(base_url=fake_admin_chat_server)
    return connector


def test_plan_mutation_uses_llm_recipients(fake_admin_chat_server, monkeypatch):
    connector = _connector(fake_admin_chat_server)
    fake_router = _FakeRouter(
        plan={
            "recipients": ["ops@example.com"],
            "subject": "Weekly summary",
            "body_html": "<p>All good.</p>",
            "summary": "Email ops@example.com a weekly summary",
        }
    )
    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake_router)

    ctx = ConnectorContext(tenant_id="t1")
    plan = asyncio.run(connector.plan_mutation("send the weekly summary to ops", ctx))

    assert plan.recipients == ["ops@example.com"]
    assert plan.subject == "Weekly summary"


def test_plan_mutation_falls_back_to_default_recipients(fake_admin_chat_server, monkeypatch):
    connector = _connector(fake_admin_chat_server, config={"default_recipients": ["default@example.com"]})
    fake_router = _FakeRouter(
        plan={"recipients": [], "subject": "Update", "body_html": "<p>Hi</p>", "summary": "Send update"}
    )
    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake_router)

    ctx = ConnectorContext(tenant_id="t1")
    plan = asyncio.run(connector.plan_mutation("send an update", ctx))

    assert plan.recipients == ["default@example.com"]


def test_plan_mutation_raises_when_no_recipients_available(fake_admin_chat_server, monkeypatch):
    connector = _connector(fake_admin_chat_server)  # no default_recipients configured
    fake_router = _FakeRouter(
        plan={"recipients": [], "subject": "Update", "body_html": "<p>Hi</p>", "summary": "Send update"}
    )
    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake_router)

    ctx = ConnectorContext(tenant_id="t1")
    with pytest.raises(RuntimeError, match="No recipients"):
        asyncio.run(connector.plan_mutation("send an update", ctx))


def test_plan_mutation_raises_when_no_api_key_configured(fake_admin_chat_server):
    connector = _connector(fake_admin_chat_server, secret=None)
    ctx = ConnectorContext(tenant_id="t1")
    with pytest.raises(RuntimeError, match="admin_chat platform API key"):
        asyncio.run(connector.plan_mutation("send an update", ctx))


def test_plan_mutation_propagates_llm_failure(fake_admin_chat_server, monkeypatch):
    connector = _connector(fake_admin_chat_server)
    fake_router = _FakeRouter(error=RuntimeError("no LLM provider configured"))
    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake_router)

    ctx = ConnectorContext(tenant_id="t1")
    with pytest.raises(RuntimeError, match="no LLM provider configured"):
        asyncio.run(connector.plan_mutation("send an update", ctx))


def test_execute_mutation_sends_real_request_and_succeeds(fake_admin_chat_server):
    connector = _connector(fake_admin_chat_server)
    ctx = ConnectorContext(tenant_id="t1")
    plan = NotificationPlan(
        recipients=["ops@example.com"],
        subject="Weekly summary",
        body_html="<p>All good.</p>",
        summary="Email ops@example.com a weekly summary",
    )

    result = asyncio.run(connector.execute_mutation(plan.model_dump(mode="json"), ctx))

    assert result.success is True
    assert "ops@example.com" in result.answer


def test_execute_mutation_surfaces_admin_chat_failure(fake_admin_chat_server):
    connector = _connector(fake_admin_chat_server)
    ctx = ConnectorContext(tenant_id="t1")
    plan = NotificationPlan(
        recipients=["ops@example.com"],
        subject="trigger-failure",
        body_html="<p>All good.</p>",
        summary="Trigger a failure",
    )

    result = asyncio.run(connector.execute_mutation(plan.model_dump(mode="json"), ctx))

    assert result.success is False
    assert "upstream email provider" in result.error


def test_execute_mutation_surfaces_auth_failure(fake_admin_chat_server):
    connector = _connector(fake_admin_chat_server, secret="wrong-key")
    ctx = ConnectorContext(tenant_id="t1")
    plan = NotificationPlan(
        recipients=["ops@example.com"], subject="Hi", body_html="<p>Hi</p>", summary="Hi"
    )

    with pytest.raises(Exception):
        asyncio.run(connector.execute_mutation(plan.model_dump(mode="json"), ctx))


def test_query_is_a_clean_unsupported_failure(fake_admin_chat_server):
    connector = _connector(fake_admin_chat_server)
    ctx = ConnectorContext(tenant_id="t1")
    result = asyncio.run(connector.query("how many orders shipped?", ctx))
    assert result.success is False
    assert "only supports action requests" in result.error


def test_connection_reflects_whether_a_secret_is_configured(fake_admin_chat_server):
    with_secret = _connector(fake_admin_chat_server, secret="valid-key")
    without_secret = _connector(fake_admin_chat_server, secret=None)
    ctx = ConnectorContext(tenant_id="t1")
    assert asyncio.run(with_secret.test_connection(ctx)) is True
    assert asyncio.run(without_secret.test_connection(ctx)) is False
