"""Unit tests for the DHIS2 connection-picker-via-model-listing design.

Confirms: (1) GET /v1/models with a Bearer token lists that org's real DHIS2 connections as
synthetic model ids, (2) a missing/invalid key just yields no dhis2:* entries rather than an
error, (3) POST /v1/chat/completions with a dhis2:<id>:<slug> model parses out the connection
id correctly and forwards it, (4) malformed dhis2 model ids are rejected with 400.
"""

import httpx
import respx
from fastapi.testclient import TestClient

from main import app

client = TestClient(app)


class TestListModelsIncludesConnections:
    @respx.mock
    def test_bearer_token_yields_dhis2_models_from_real_connections(self):
        respx.get("http://admin_chat:8001/api/v1/portal/connection/dhis2").mock(
            return_value=httpx.Response(200, json=[
                {"id": "conn-1", "org_id": "org-1", "display_name": "General Hospital Lagos",
                 "dhis2_url": "https://dhis2.example.org", "status": "active",
                 "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"},
                {"id": "conn-2", "org_id": "org-1", "display_name": "State MoH HQ",
                 "dhis2_url": "https://dhis2b.example.org", "status": "active",
                 "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"},
            ])
        )
        resp = client.get("/v1/models", headers={"Authorization": "Bearer sk-test-123"})
        assert resp.status_code == 200
        ids = [m["id"] for m in resp.json()["data"]]
        assert "dhis2:conn-1:General-Hospital-Lagos" in ids
        assert "dhis2:conn-2:State-MoH-HQ" in ids
        assert "hivalink" in ids

    def test_no_authorization_header_yields_no_dhis2_models(self):
        resp = client.get("/v1/models")
        assert resp.status_code == 200
        ids = [m["id"] for m in resp.json()["data"]]
        assert not any(i.startswith("dhis2:") for i in ids)

    @respx.mock
    def test_unauthorized_key_yields_no_dhis2_models_not_an_error(self):
        respx.get("http://admin_chat:8001/api/v1/portal/connection/dhis2").mock(
            return_value=httpx.Response(403)
        )
        resp = client.get("/v1/models", headers={"Authorization": "Bearer sk-bad-key"})
        assert resp.status_code == 200
        ids = [m["id"] for m in resp.json()["data"]]
        assert not any(i.startswith("dhis2:") for i in ids)


def _body(model: str):
    return {"model": model, "messages": [{"role": "user", "content": "What is the malaria trend?"}], "user": "conv-9"}


class TestDhis2ChatRouting:
    @respx.mock
    def test_routes_to_the_selected_connection(self):
        route = respx.post("http://admin_chat:8001/api/v1/portal/chat/query").mock(
            return_value=httpx.Response(200, json={
                "success": True, "answer": "Malaria cases rose 12% this quarter.",
                "session_id": "s1", "query_id": "q1",
            })
        )
        resp = client.post(
            "/v1/chat/completions",
            json=_body("dhis2:conn-1:General-Hospital-Lagos"),
            headers={"Authorization": "Bearer sk-test-123"},
        )
        assert resp.status_code == 200
        sent_body = route.calls.last.request.content
        import json as _json
        assert _json.loads(sent_body)["connection_id"] == "conn-1"
        assert route.calls.last.request.headers["X-API-Key"] == "sk-test-123"
        assert resp.json()["choices"][0]["message"]["content"] == "Malaria cases rose 12% this quarter."

    def test_missing_authorization_is_401(self):
        resp = client.post("/v1/chat/completions", json=_body("dhis2:conn-1:x"))
        assert resp.status_code == 401

    def test_malformed_model_id_is_400(self):
        resp = client.post(
            "/v1/chat/completions",
            json=_body("dhis2:"),
            headers={"Authorization": "Bearer sk-test-123"},
        )
        assert resp.status_code == 400

    @respx.mock
    def test_stale_connection_id_degrades_to_a_chat_message(self):
        respx.post("http://admin_chat:8001/api/v1/portal/chat/query").mock(return_value=httpx.Response(404))
        resp = client.post(
            "/v1/chat/completions",
            json=_body("dhis2:conn-deleted:x"),
            headers={"Authorization": "Bearer sk-test-123"},
        )
        assert resp.status_code == 200
        assert "no longer exists" in resp.json()["choices"][0]["message"]["content"].lower()

    @respx.mock
    def test_admin_chat_unreachable_degrades_to_a_chat_message_not_a_500(self):
        """Surfaced by a live smoke test against a real LibreChat instance with admin_chat not
        running: this previously raised an unhandled httpx.ConnectError -> raw 500."""
        respx.post("http://admin_chat:8001/api/v1/portal/chat/query").mock(
            side_effect=httpx.ConnectError("Temporary failure in name resolution")
        )
        resp = client.post(
            "/v1/chat/completions",
            json=_body("dhis2:conn-1:x"),
            headers={"Authorization": "Bearer sk-test-123"},
        )
        assert resp.status_code == 200
        assert "unavailable" in resp.json()["choices"][0]["message"]["content"].lower()
