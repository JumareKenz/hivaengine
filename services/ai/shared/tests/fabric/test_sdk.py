"""
SDK tests, driven against a real ASGI app over real HTTP (httpx ASGITransport).

The app here is a small stand-in for the capability surface rather than the orchestrator itself,
because what is under test is the *client*: that it speaks the documented shape, and — the point that
matters — that a server-side typed failure re-raises as the same exception class locally, so
`except PermissionDenied` behaves identically in-process and over the wire.
"""

import pytest
from fastapi import FastAPI, HTTPException

from shared.fabric.composition.errors import WorkflowNotFound, WorkflowValidationFailed
from shared.fabric.contracts import (
    CapabilityError,
    CapabilityNotFound,
    CapabilityUnavailable,
    InvalidCapabilityInput,
    PermissionDenied,
)
from shared.fabric.sdk import HivaClient

DESCRIPTOR = {
    "name": "data.query",
    "version": "1.0.0",
    "title": "Query data",
    "description": "Ask a question.",
    "category": "data",
    "stability": "beta",
    "input_schema": {
        "type": "object",
        "properties": {"question": {"type": "string", "minLength": 1}},
        "required": ["question"],
    },
    "output_schema": {"type": "object", "properties": {"answer": {"type": "string"}}},
}


def build_app() -> FastAPI:
    app = FastAPI()

    @app.get("/api/v2/capabilities")
    async def list_caps(include_deprecated: bool = False):
        return [{"name": "data.query", "version": "1.0.0", "title": "Query data"}]

    @app.get("/api/v2/capabilities/{name}")
    async def describe(name: str, version: str | None = None):
        if name != "data.query":
            raise HTTPException(404, detail={"code": "capability_not_found", "message": f"No {name}"})
        return DESCRIPTOR

    @app.get("/api/v2/capabilities/{name}/health")
    async def health(name: str, version: str | None = None):
        return {"status": "healthy", "upstream": {"db": "healthy"}}

    @app.post("/api/v2/capabilities/{name}/invoke")
    async def invoke(name: str, body: dict):
        payload = body.get("payload", {})
        if name == "forbidden.cap":
            raise HTTPException(403, detail={
                "code": "permission_denied", "message": "nope", "details": {"required_roles": ["org_admin"]}
            })
        if name == "broken.cap":
            raise HTTPException(503, detail={"code": "capability_unavailable", "message": "upstream down"})
        if not payload.get("question"):
            raise HTTPException(422, detail={"code": "invalid_input", "message": "question is required"})
        return {
            "success": True, "capability": name, "version": "1.0.0",
            "output": {"answer": f"you asked: {payload['question']}"},
            "execution_ms": 12, "correlation_id": "corr-1",
        }

    @app.get("/health/diagnostics")
    async def diagnostics():
        return {"status": "healthy", "capabilities": {"data.query@1.0.0": {"status": "healthy"}}}

    @app.get("/api/v2/workflows")
    async def list_workflows():
        return [{"name": "test.flow", "version": "0.1.0", "title": "Test flow"}]

    @app.get("/api/v2/workflows/{name}")
    async def describe_workflow(name: str, version: str | None = None):
        if name != "test.flow":
            raise HTTPException(404, detail={"code": "workflow_not_found", "message": f"No {name}"})
        return {"name": "test.flow", "version": "0.1.0", "title": "Test flow", "steps": ["s1"]}

    @app.post("/api/v2/workflows/validate")
    async def validate_workflow(body: dict):
        if body["name"] == "bad.flow":
            raise HTTPException(422, detail={"code": "workflow_validation_failed", "message": "step unresolved"})
        return {"workflow": "test.flow@0.1.0", "valid": True, "batches": [["s1"]], "resolved_steps": {"s1": "data.query@1.0.0"}}

    @app.post("/api/v2/workflows/execute")
    async def execute_workflow(body: dict):
        return {
            "workflow": "test.flow", "version": "0.1.0", "success": True, "correlation_id": "corr-1",
            "halted_at": None, "halt_message": None,
            "output": {"s1": {"answer": "ok"}},
            "steps": {"s1": {"success": True, "capability": "data.query", "version": "1.0.0", "output": {"answer": "ok"}}},
            "evidence": {
                "s1": {
                    "step_id": "s1", "capability": "data.query", "version": "1.0.0", "success": True,
                    "input_hash": "abc", "output_hash": "def", "confidence": None, "execution_ms": 5,
                    "correlation_id": "corr-1", "approval_required": False, "error": None, "skipped": False,
                }
            },
        }

    return app


@pytest.fixture
def client():
    import httpx

    sdk = HivaClient("http://test", token="jwt-token")
    sdk._client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build_app()),
        base_url="http://test",
        headers={"Authorization": "Bearer jwt-token"},
    )
    return sdk


@pytest.mark.asyncio
class TestDiscovery:
    async def test_lists_capabilities(self, client):
        async with client:
            assert (await client.list_capabilities())[0]["name"] == "data.query"

    async def test_describe_returns_the_published_contract(self, client):
        async with client:
            descriptor = await client.capability("data.query").describe()

        assert descriptor["input_schema"]["required"] == ["question"]

    async def test_health_and_diagnostics(self, client):
        async with client:
            assert (await client.capability("data.query").health())["status"] == "healthy"
            assert (await client.diagnostics())["status"] == "healthy"


@pytest.mark.asyncio
class TestInvocation:
    async def test_invoke_returns_a_typed_result(self, client):
        async with client:
            result = await client.capability("data.query").invoke({"question": "how many?"})

        assert result.success is True
        assert result.output["answer"] == "you asked: how many?"
        assert result.execution_ms == 12

    async def test_a_handle_binds_the_name_once(self, client):
        async with client:
            handle = client.capability("data.query")
            first = await handle.invoke({"question": "a"})
            second = await handle.invoke({"question": "b"})

        assert first.output["answer"] != second.output["answer"]


@pytest.mark.asyncio
class TestErrorParity:
    """The property that makes this a real view of the platform: the same exception class is raised
    whether a capability ran in-process or across the network."""

    @pytest.mark.parametrize(
        ("name", "payload", "expected"),
        [
            ("forbidden.cap", {"question": "x"}, PermissionDenied),
            ("broken.cap", {"question": "x"}, CapabilityUnavailable),
            ("data.query", {}, InvalidCapabilityInput),
        ],
    )
    async def test_server_errors_reraise_as_the_same_class(self, client, name, payload, expected):
        async with client:
            with pytest.raises(expected):
                await client.capability(name).invoke(payload)

    async def test_error_details_survive_the_round_trip(self, client):
        async with client:
            with pytest.raises(PermissionDenied) as exc:
                await client.capability("forbidden.cap").invoke({"question": "x"})

        assert exc.value.details["required_roles"] == ["org_admin"]

    async def test_unknown_capability_raises_not_found(self, client):
        async with client:
            with pytest.raises(CapabilityNotFound):
                await client.capability("nope.missing").describe()

    async def test_every_raised_error_is_a_capability_error(self, client):
        """So a caller can catch the base class and handle anything the platform can report."""
        async with client:
            with pytest.raises(CapabilityError):
                await client.capability("broken.cap").invoke({"question": "x"})


@pytest.mark.asyncio
class TestLocalValidation:
    async def test_validates_against_the_servers_own_schema(self, client):
        """Not a second copy of the contract — it fetches the same schema the host validates with,
        so local and remote verdicts cannot diverge."""
        pytest.importorskip("jsonschema")

        async with client:
            problems = await client.capability("data.query").validate_payload({})

        assert problems and "question" in problems[0]

    async def test_a_valid_payload_reports_no_problems(self, client):
        pytest.importorskip("jsonschema")

        async with client:
            assert await client.capability("data.query").validate_payload({"question": "hi"}) == []

    async def test_missing_jsonschema_does_not_block_sending(self, client, monkeypatch):
        """An absent optional dependency must not make the client refuse requests the server would
        have accepted — server-side validation is the authority regardless."""
        import builtins

        real_import = builtins.__import__

        def no_jsonschema(name, *args, **kwargs):
            if name == "jsonschema":
                raise ImportError("not installed")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", no_jsonschema)

        async with client:
            assert await client.capability("data.query").validate_payload({}) == []


class TestConstruction:
    def test_correlation_id_is_forwarded_so_callers_can_stitch_their_own_traces(self):
        sdk = HivaClient("http://test", token="t", correlation_id="caller-request-99")

        assert sdk._client.headers["x-correlation-id"] == "caller-request-99"

    def test_token_is_sent_as_a_bearer_credential(self):
        assert HivaClient("http://test", token="abc")._client.headers["authorization"] == "Bearer abc"


@pytest.mark.asyncio
class TestWorkflows:
    """Same style as TestDiscovery/TestInvocation above, for the four workflow methods."""

    async def test_lists_workflows(self, client):
        async with client:
            assert (await client.list_workflows())[0]["name"] == "test.flow"

    async def test_describes_a_workflow(self, client):
        async with client:
            detail = await client.describe_workflow("test.flow")
        assert detail["steps"] == ["s1"]

    async def test_describe_unknown_workflow_raises_workflow_not_found(self, client):
        async with client:
            with pytest.raises(WorkflowNotFound):
                await client.describe_workflow("nope.missing")

    async def test_validates_a_workflow_without_executing_it(self, client):
        async with client:
            plan = await client.validate_workflow("test.flow")
        assert plan["valid"] is True
        assert plan["batches"] == [["s1"]]

    async def test_invalid_workflow_raises_workflow_validation_failed(self, client):
        async with client:
            with pytest.raises(WorkflowValidationFailed):
                await client.validate_workflow("bad.flow")

    async def test_executes_a_workflow_and_returns_a_typed_result(self, client):
        async with client:
            result = await client.execute_workflow("test.flow", {"claim_id": "CLM1"})

        assert result.success is True
        assert result.output["s1"]["answer"] == "ok"
        assert result.evidence["s1"].confidence is None
        assert result.steps["s1"]["output"]["answer"] == "ok"  # never lose provenance
