"""Unit tests for the adapter's model-routing and request/response translation.

Uses respx to mock the real HTTP calls to admin_chat/chatbot_platform — no live services
needed. Confirms: (1) model id selects the right backend, (2) the caller's Authorization
header is forwarded as X-API-Key unchanged (auth stays owned by the target service, not
this adapter), (3) 402/401/403 from the backend degrade to a readable chat message rather
than a raw HTTP error, (4) unknown model ids are rejected.
"""

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from main import app

client = TestClient(app)


def _body(model: str, message: str = "What is my org's HIU balance?", user: str = "conv-1"):
    return {"model": model, "messages": [{"role": "user", "content": message}], "user": user}


class TestModels:
    def test_list_models_includes_hivalink(self):
        resp = client.get("/v1/models")
        assert resp.status_code == 200
        ids = [m["id"] for m in resp.json()["data"]]
        assert "hivalink" in ids


class TestHivaLinkRouting:
    @respx.mock
    def test_forwards_bearer_token_as_x_api_key_and_returns_answer(self):
        route = respx.post("http://admin_chat:8001/api/v2/platform/query").mock(
            return_value=httpx.Response(200, json={"answer": "Your balance is 42 HIU.", "success": True})
        )
        resp = client.post(
            "/v1/chat/completions",
            json=_body("hivalink"),
            headers={"Authorization": "Bearer sk-test-123"},
        )
        assert resp.status_code == 200
        assert route.calls.last.request.headers["X-API-Key"] == "sk-test-123"
        assert resp.json()["choices"][0]["message"]["content"] == "Your balance is 42 HIU."

    def test_missing_authorization_header_is_401(self):
        resp = client.post("/v1/chat/completions", json=_body("hivalink"))
        assert resp.status_code == 401
        assert "error" in resp.json()

    @respx.mock
    def test_insufficient_hiu_balance_degrades_to_a_chat_message(self):
        respx.post("http://admin_chat:8001/api/v2/platform/query").mock(return_value=httpx.Response(402))
        resp = client.post(
            "/v1/chat/completions",
            json=_body("hivalink"),
            headers={"Authorization": "Bearer sk-test-123"},
        )
        assert resp.status_code == 200
        assert "insufficient" in resp.json()["choices"][0]["message"]["content"].lower()

    @respx.mock
    def test_unscoped_key_degrades_to_a_chat_message(self):
        respx.post("http://admin_chat:8001/api/v2/platform/query").mock(return_value=httpx.Response(403))
        resp = client.post(
            "/v1/chat/completions",
            json=_body("hivalink"),
            headers={"Authorization": "Bearer sk-test-123"},
        )
        assert resp.status_code == 200
        assert "not authorized" in resp.json()["choices"][0]["message"]["content"].lower()

    @respx.mock
    def test_no_db_connection_surfaces_the_backend_error_message(self):
        """A real end-to-end test against a freshly signed-up org (no database connection
        registered yet) got a bare "No answer returned." — admin_chat's `success: false`
        response actually carries a specific, actionable message in `error`, which the old code
        never looked at."""
        respx.post("http://admin_chat:8001/api/v2/platform/query").mock(
            return_value=httpx.Response(
                200,
                json={
                    "success": False,
                    "answer": None,
                    "explanation": None,
                    "error": "No primary database is configured for your organisation. Register a database connection first.",
                },
            )
        )
        resp = client.post(
            "/v1/chat/completions",
            json=_body("hivalink"),
            headers={"Authorization": "Bearer sk-test-123"},
        )
        assert resp.status_code == 200
        assert (
            resp.json()["choices"][0]["message"]["content"]
            == "No primary database is configured for your organisation. Register a database connection first."
        )

    @respx.mock
    def test_admin_chat_unreachable_degrades_to_a_chat_message_not_a_500(self):
        """A live smoke test against a real LibreChat instance surfaced this exact case as an
        unhandled httpx.ConnectError -> raw 500 when the backend service wasn't running."""
        respx.post("http://admin_chat:8001/api/v2/platform/query").mock(
            side_effect=httpx.ConnectError("Temporary failure in name resolution")
        )
        resp = client.post(
            "/v1/chat/completions",
            json=_body("hivalink"),
            headers={"Authorization": "Bearer sk-test-123"},
        )
        assert resp.status_code == 200
        assert "unavailable" in resp.json()["choices"][0]["message"]["content"].lower()


class TestHivaAssistantRouting:
    @respx.mock
    def test_routes_by_slug_and_forwards_session_id(self):
        route = respx.post("http://chatbot_platform:8400/api/v1/chat/acme-support").mock(
            return_value=httpx.Response(200, json={
                "conversation_id": "00000000-0000-0000-0000-000000000000",
                "message_id": "00000000-0000-0000-0000-000000000000",
                "answer": "Hi! How can I help?",
                "confidence_level": "HIGH", "confidence_score": 0.9,
                "is_grounded": True, "citations": [],
                "retrieval_time_ms": 10, "generation_time_ms": 20,
            })
        )
        resp = client.post("/v1/chat/completions", json=_body("hiva-assistant:acme-support", user="conv-42"))
        assert resp.status_code == 200
        assert route.calls.last.request.headers["X-Session-ID"] == "conv-42"
        assert resp.json()["choices"][0]["message"]["content"] == "Hi! How can I help?"

    @respx.mock
    def test_unknown_slug_degrades_to_a_chat_message(self):
        respx.post("http://chatbot_platform:8400/api/v1/chat/nonexistent").mock(return_value=httpx.Response(404))
        resp = client.post("/v1/chat/completions", json=_body("hiva-assistant:nonexistent"))
        assert resp.status_code == 200
        assert "no hiva assistant found" in resp.json()["choices"][0]["message"]["content"].lower()

    @respx.mock
    def test_chatbot_platform_unreachable_degrades_to_a_chat_message_not_a_500(self):
        """Surfaced by a live smoke test against a real LibreChat instance with
        chatbot_platform not running: this previously raised an unhandled httpx.ConnectError."""
        respx.post("http://chatbot_platform:8400/api/v1/chat/acme-support").mock(
            side_effect=httpx.ConnectError("Temporary failure in name resolution")
        )
        resp = client.post("/v1/chat/completions", json=_body("hiva-assistant:acme-support"))
        assert resp.status_code == 200
        assert "unavailable" in resp.json()["choices"][0]["message"]["content"].lower()


class TestUnknownModel:
    def test_unknown_model_is_404(self):
        resp = client.post(
            "/v1/chat/completions",
            json=_body("something-else"),
            headers={"Authorization": "Bearer sk-test-123"},
        )
        assert resp.status_code == 404


class TestNoUserMessage:
    def test_no_user_message_is_400(self):
        resp = client.post(
            "/v1/chat/completions",
            json={"model": "hivalink", "messages": [{"role": "system", "content": "setup"}]},
            headers={"Authorization": "Bearer sk-test-123"},
        )
        assert resp.status_code == 400
