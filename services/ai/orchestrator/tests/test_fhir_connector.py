"""
Real end-to-end exercise of FhirConnector against an actual local HTTP server — not mocked
transport — mirroring test_rest_api_connector.py's exact convention (a real local FastAPI test
server, not the live public HAPI FHIR server that's reserved for E2E verification). Only the LLM
planning/summarizing calls are faked (no LLM provider is configured in this dev environment),
matching the same "deferred import, fails clean" contract graph/nodes/planner.py already relies on.
"""

import asyncio
import json
import threading

import pytest
import uvicorn
from fastapi import FastAPI

from app.tools.connectors.base import ConnectorContext
from app.tools.connectors.credential_resolver import ResolvedConnection
from app.tools.connectors.fhir import FhirConnector, _flatten_resource

_CAPABILITY_STATEMENT = {
    "resourceType": "CapabilityStatement",
    "fhirVersion": "4.0.1",
    "rest": [
        {
            "resource": [
                {
                    "type": "Patient",
                    "interaction": [{"code": "search-type"}, {"code": "read"}],
                    "searchParam": [{"name": "family", "type": "string", "documentation": "Family name"}],
                },
                {
                    "type": "Observation",
                    "interaction": [{"code": "search-type"}],
                    "searchParam": [{"name": "code", "type": "token"}],
                },
                {
                    "type": "AuditEvent",  # no search-type interaction -> must be excluded
                    "interaction": [{"code": "create"}],
                    "searchParam": [],
                },
                {
                    "type": "Condition",
                    "interaction": [{"code": "search-type"}],
                    "searchParam": [{"name": "code", "type": "token"}],
                },
            ]
        }
    ],
}

_PATIENT_BUNDLE = {
    "resourceType": "Bundle",
    "entry": [{"resource": {"resourceType": "Patient", "id": "1", "name": [{"family": "Smith"}]}}],
}

_OBSERVATION_BUNDLE = {
    "resourceType": "Bundle",
    "entry": [
        {
            "resource": {
                "resourceType": "Observation",
                "id": "obs1",
                "code": {"coding": [{"system": "http://loinc.org", "code": "1234-5", "display": "Test"}]},
                "subject": {"reference": "Patient/1"},
            }
        },
        {
            "resource": {
                "resourceType": "Observation",
                "id": "obs2",
                "code": {"coding": [{"system": "http://example.org/local-codes", "code": "X1", "display": "Local"}]},
            }
        },
    ],
}

_OPERATION_OUTCOME = {
    "resourceType": "OperationOutcome",
    "issue": [{"severity": "error", "diagnostics": "unknown search parameter"}],
}


@pytest.fixture(scope="module")
def fake_fhir_server():
    app = FastAPI()

    @app.get("/metadata")
    async def metadata():
        return _CAPABILITY_STATEMENT

    @app.get("/Patient")
    async def patients():
        return _PATIENT_BUNDLE

    @app.get("/Observation")
    async def observations():
        return _OBSERVATION_BUNDLE

    @app.get("/Condition")
    async def conditions():
        return _OPERATION_OUTCOME

    config = uvicorn.Config(app, host="127.0.0.1", port=8972, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    async def wait_ready():
        for _ in range(100):
            if server.started:
                return
            await asyncio.sleep(0.02)
        raise RuntimeError("fake FHIR server did not start")

    asyncio.run(wait_ready())
    yield "http://127.0.0.1:8972"
    server.should_exit = True
    thread.join(timeout=5)


class _FakeCredentialResolver:
    def __init__(self, config: dict, secret: str | None = None) -> None:
        self._resolved = ResolvedConnection(secret=secret, config=config)
        self.last_connection_id: str | None = None

    async def resolve(self, tenant_id: str, *, connection_id: str | None = None) -> ResolvedConnection:
        self.last_connection_id = connection_id
        return self._resolved


class _FakeRouter:
    def __init__(self, plan: dict, answer: str) -> None:
        self._plan = plan
        self._answer = answer

    async def chat(self, messages, task, temperature=0.0):
        return json.dumps(self._plan)

    async def generate(self, prompt, task, temperature=0.0):
        return self._answer


def test_flatten_resource_maps_recognized_fhir_system_to_hiva_system():
    row = _flatten_resource(_OBSERVATION_BUNDLE["entry"][0]["resource"])
    assert row == {
        "resource_type": "Observation",
        "id": "obs1",
        "code_system": "http://loinc.org",
        "code": "1234-5",
        "display": "Test",
        "hiva_system": "loinc",
        "subject": "Patient/1",
    }


def test_flatten_resource_leaves_unrecognized_system_as_none_not_guessed():
    row = _flatten_resource(_OBSERVATION_BUNDLE["entry"][1]["resource"])
    assert row["code_system"] == "http://example.org/local-codes"
    assert row["hiva_system"] is None
    assert "subject" not in row  # no subject on this resource — never fabricated


def test_flatten_resource_with_no_code_has_no_code_fields():
    row = _flatten_resource({"resourceType": "Patient", "id": "1"})
    assert row == {"resource_type": "Patient", "id": "1"}


def test_fetch_schema_forwards_the_callers_connection_id_to_the_resolver(fake_fhir_server):
    """Multi-Connection Querying foundation: a real regression this test would have caught
    immediately — `ctx.connection_id` used to be silently dropped by every connector."""
    resolver = _FakeCredentialResolver(config={"base_url": fake_fhir_server})
    connector = FhirConnector(credential_resolver=resolver)

    asyncio.run(connector.fetch_schema(ConnectorContext(tenant_id="t1", connection_id="conn-42")))
    assert resolver.last_connection_id == "conn-42"


def test_fetch_schema_reports_only_search_type_queryable_resources(fake_fhir_server):
    connector = FhirConnector(credential_resolver=_FakeCredentialResolver(config={"base_url": fake_fhir_server}))
    ctx = ConnectorContext(tenant_id="t1")
    schema = asyncio.run(connector.fetch_schema(ctx))

    assert schema.connector_type == "fhir"
    names = {e.name for e in schema.entities}
    assert names == {"Patient", "Observation", "Condition"}  # AuditEvent excluded: no search-type interaction
    patient_entity = next(e for e in schema.entities if e.name == "Patient")
    assert patient_entity.fields[0]["name"] == "family"


def test_query_calls_real_endpoint_and_flattens_bundle(fake_fhir_server, monkeypatch):
    connector = FhirConnector(credential_resolver=_FakeCredentialResolver(config={"base_url": fake_fhir_server}))
    fake_router = _FakeRouter(
        plan={"resource_type": "Observation", "params": {}},
        answer="There are 2 observations, one LOINC-coded.",
    )
    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake_router)

    ctx = ConnectorContext(tenant_id="t1")
    result = asyncio.run(connector.query("Find lab observations", ctx))

    assert result.success is True
    assert result.row_count == 2
    assert result.data[0]["hiva_system"] == "loinc"
    assert result.data[1]["hiva_system"] is None
    assert result.answer == "There are 2 observations, one LOINC-coded."
    assert result.query_used == f"GET {fake_fhir_server}/Observation"


def test_query_rejects_llm_hallucinated_resource_type(fake_fhir_server, monkeypatch):
    connector = FhirConnector(credential_resolver=_FakeCredentialResolver(config={"base_url": fake_fhir_server}))
    fake_router = _FakeRouter(plan={"resource_type": "NotARealResource", "params": {}}, answer="n/a")
    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake_router)

    ctx = ConnectorContext(tenant_id="t1")
    result = asyncio.run(connector.query("anything", ctx))
    assert result.success is False
    assert "unknown resource type" in result.error


def test_query_degrades_cleanly_on_operation_outcome(fake_fhir_server, monkeypatch):
    """The real fake server's /Condition route returns a real OperationOutcome (the CapabilityStatement
    fixture declares Condition as search-type-queryable, so the LLM plan can legitimately pick it) —
    proves the connector reports this as a clean query failure, never a crash or a fabricated result."""
    connector = FhirConnector(credential_resolver=_FakeCredentialResolver(config={"base_url": fake_fhir_server}))
    fake_router = _FakeRouter(plan={"resource_type": "Condition", "params": {}}, answer="n/a")
    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake_router)

    ctx = ConnectorContext(tenant_id="t1")
    result = asyncio.run(connector.query("find conditions", ctx))
    assert result.success is False
    assert "OperationOutcome" in result.error
    assert "unknown search parameter" in result.error


def test_query_degrades_cleanly_when_no_search_type_resources_declared(monkeypatch):
    async def _empty_schema(self, ctx):
        from app.tools.connectors.base import SchemaDescriptor

        return SchemaDescriptor(connector_type="fhir", entities=[], raw={})

    connector = FhirConnector(credential_resolver=_FakeCredentialResolver(config={"base_url": "http://unused"}))
    monkeypatch.setattr(FhirConnector, "fetch_schema", _empty_schema)

    ctx = ConnectorContext(tenant_id="t1")
    result = asyncio.run(connector.query("anything", ctx))
    assert result.success is False
    assert "no search-type-queryable" in result.error


def test_query_degrades_cleanly_when_llm_unavailable(fake_fhir_server):
    # No monkeypatch of get_model_router -> the real one runs, and with no LLM providers
    # configured in this dev environment it raises, which must surface as a clean failure.
    connector = FhirConnector(credential_resolver=_FakeCredentialResolver(config={"base_url": fake_fhir_server}))
    ctx = ConnectorContext(tenant_id="t1")
    result = asyncio.run(connector.query("Find patients", ctx))
    assert result.success is False
    assert result.error


def test_auth_headers_included_when_secret_present(fake_fhir_server, monkeypatch):
    connector = FhirConnector(
        credential_resolver=_FakeCredentialResolver(config={"base_url": fake_fhir_server}, secret="tok123")
    )
    fake_router = _FakeRouter(plan={"resource_type": "Patient", "params": {}}, answer="ok")
    monkeypatch.setattr("app.providers.model_router.get_model_router", lambda: fake_router)

    seen_headers = {}
    import httpx

    real_get = httpx.AsyncClient.get

    async def spy_get(self, url, *args, **kwargs):
        seen_headers.update(kwargs.get("headers") or {})
        return await real_get(self, url, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "get", spy_get)

    ctx = ConnectorContext(tenant_id="t1")
    asyncio.run(connector.query("Find patients", ctx))
    assert seen_headers.get("Authorization") == "Bearer tok123"


def test_test_connection_true_for_real_capability_statement(fake_fhir_server):
    connector = FhirConnector(credential_resolver=_FakeCredentialResolver(config={"base_url": fake_fhir_server}))
    ctx = ConnectorContext(tenant_id="t1")
    assert asyncio.run(connector.test_connection(ctx)) is True


def test_test_connection_false_when_base_url_missing():
    connector = FhirConnector(credential_resolver=_FakeCredentialResolver(config={}))
    ctx = ConnectorContext(tenant_id="t1")
    assert asyncio.run(connector.test_connection(ctx)) is False
