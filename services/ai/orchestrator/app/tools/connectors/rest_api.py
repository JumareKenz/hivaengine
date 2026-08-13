"""
A generic connector for arbitrary tenant-registered REST APIs — no assumptions about what the
API is for. Every tenant-specific detail (base_url, auth, which endpoints exist) comes from a
`connections` row (connector_type="rest_api"); this file only knows how to turn a natural-
language question into "call one of these registered endpoints, then summarize the JSON back."

Unlike UniversalSqlConnector, which delegates NL -> query translation to admin_chat's existing
UniversalNL2SQLEngine, there is no equivalent existing HIVA service for arbitrary REST APIs — so
this connector does the NL translation itself via ModelRouter (shared/llm), in two small LLM
calls: pick-an-endpoint-and-fill-params, then summarize-the-response. Both degrade to a clear
failure (never a crash) if the LLM call fails, matching graph/nodes/planner.py's fallback pattern.

Endpoints are configured either directly (`config.endpoints`, a small explicit list a tenant
registers by hand) or auto-derived from an OpenAPI spec (`config.openapi_spec_url`) the first
time fetch_schema runs — this connector never assumes an OpenAPI spec exists, since plenty of
real internal APIs don't have one.
"""

import json
import time
from typing import Any, ClassVar

import httpx
from pydantic import BaseModel

from app.core.phi_transforms import redact_free_text
from app.providers.task_types import TaskType
from app.tools.connectors.base import (
    Connector,
    ConnectorContext,
    ConnectorQueryResult,
    SchemaDescriptor,
    SchemaEntity,
)
from app.tools.connectors.credential_resolver import ConnectionCredentialResolver, ResolvedConnection

_PLAN_SYSTEM_PROMPT = """You are choosing which REST API endpoint answers a user's question, and \
what query/path parameters to send. Available endpoints (JSON): {endpoints}

Respond with ONLY a JSON object, no prose: {{"endpoint": "<name of the chosen endpoint>", \
"params": {{...query or path params as key/value strings...}}}}"""

_MUTATION_PLAN_SYSTEM_PROMPT = """You are choosing which REST API action best carries out a \
user's instruction, and what body/path parameters to send. Available actions (JSON, all \
state-changing — never a GET): {endpoints}

Respond with ONLY a JSON object, no prose: {{"endpoint": "<name of the chosen action>", \
"params": {{...body/path params as key/value strings...}}, "summary": "<one sentence describing \
exactly what this will do, for a human approving it before it runs>"}}"""


class MutationPlan(BaseModel):
    """A proposed state-changing REST call — built by `plan_mutation` (an LLM call, no network
    side effects), executed later by `execute_mutation` only after a human approves it
    (app/graph/nodes/governance_gate.py). Kept as its own model, not a `ConnectorQueryResult`,
    because a plan that hasn't run yet has no result to report."""

    endpoint_name: str
    method: str
    url: str
    params: dict[str, Any]
    summary: str


def _endpoints_from_openapi(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Minimal OpenAPI 3.x -> our flat endpoint shape. Deliberately not a full spec parser —
    just enough (path, method, summary, param names) for the LLM planning step above to have
    something to choose between; request/response schemas beyond param names aren't needed for
    that decision."""
    endpoints: list[dict[str, Any]] = []
    for path, path_item in (spec.get("paths") or {}).items():
        for method, operation in path_item.items():
            if method.upper() not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                continue
            if not isinstance(operation, dict):
                continue
            params = [p["name"] for p in operation.get("parameters", []) if isinstance(p, dict) and "name" in p]
            endpoints.append(
                {
                    "name": operation.get("operationId") or f"{method.upper()} {path}",
                    "method": method.upper(),
                    "path": path,
                    "description": operation.get("summary", operation.get("description", "")),
                    "params": params,
                }
            )
    return endpoints


class RestApiConnector:
    connector_type: ClassVar[str] = "rest_api"

    def __init__(self, credential_resolver: ConnectionCredentialResolver | None = None) -> None:
        self._credentials = credential_resolver or ConnectionCredentialResolver(connector_type="rest_api")

    async def _load_endpoints(self, resolved: ResolvedConnection) -> list[dict[str, Any]]:
        endpoints = resolved.config.get("endpoints") or []
        spec_url = resolved.config.get("openapi_spec_url")
        if not endpoints and spec_url:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.get(spec_url)
                resp.raise_for_status()
                endpoints = _endpoints_from_openapi(resp.json())
        return endpoints

    async def _resolve_base_and_endpoints(
        self, ctx: ConnectorContext
    ) -> tuple[ResolvedConnection, str, list[dict[str, Any]]]:
        resolved = await self._credentials.resolve(ctx.tenant_id, connection_id=ctx.connection_id)
        base_url = resolved.config.get("base_url")
        if not base_url:
            raise RuntimeError("This tenant's rest_api connection is missing 'base_url' in its config.")
        endpoints = await self._load_endpoints(resolved)
        if not endpoints:
            raise RuntimeError(
                "This tenant's rest_api connection has no registered endpoints and no usable "
                "openapi_spec_url — register config.endpoints or config.openapi_spec_url."
            )
        return resolved, base_url, endpoints

    def _auth_headers(self, resolved: ResolvedConnection) -> dict[str, str]:
        if not resolved.secret:
            return {}
        header_name = resolved.config.get("auth_header_name", "Authorization")
        scheme = resolved.config.get("auth_scheme", "Bearer")
        value = f"{scheme} {resolved.secret}".strip() if scheme else resolved.secret
        return {header_name: value}

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor:
        resolved = await self._credentials.resolve(ctx.tenant_id, connection_id=ctx.connection_id)
        endpoints = await self._load_endpoints(resolved)
        entities = [
            SchemaEntity(
                name=e["name"],
                description=f"{e['method']} {e['path']} — {e.get('description', '')}".strip(" —"),
                fields=[{"name": p, "type": "string", "description": ""} for p in e.get("params", [])],
            )
            for e in endpoints
        ]
        return SchemaDescriptor(connector_type=self.connector_type, entities=entities, raw={"endpoints": endpoints})

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
        started = time.monotonic()
        try:
            resolved, base_url, endpoints = await self._resolve_base_and_endpoints(ctx)
        except Exception as exc:  # noqa: BLE001 — surfaced as a normal query failure, not a crash
            return ConnectorQueryResult(success=False, source="rest_api", error=str(exc))

        # Deferred import: mirrors graph/nodes/planner.py — keeps this module importable/testable
        # without the full shared LLM stack installed.
        from app.providers.model_router import get_model_router

        router = get_model_router()
        try:
            plan_raw = await router.chat(
                [
                    {"role": "system", "content": _PLAN_SYSTEM_PROMPT.format(endpoints=json.dumps(endpoints))},
                    {"role": "user", "content": natural_language_query},
                ],
                task=TaskType.EXTRACTION,
                temperature=0.0,
            )
            plan = json.loads(plan_raw)
            endpoint = next(e for e in endpoints if e["name"] == plan["endpoint"])
            params = plan.get("params") or {}
        except Exception as exc:  # noqa: BLE001
            return ConnectorQueryResult(
                success=False,
                source="rest_api",
                error=f"Could not resolve which endpoint answers this question: {exc!r}",
                execution_ms=int((time.monotonic() - started) * 1000),
            )

        url = base_url.rstrip("/") + endpoint["path"]
        method = endpoint.get("method", "GET").upper()
        headers = self._auth_headers(resolved)

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                if method == "GET":
                    resp = await client.get(url, params=params, headers=headers)
                else:
                    resp = await client.request(method, url, json=params, headers=headers)
                resp.raise_for_status()
                payload = resp.json()
        except Exception as exc:  # noqa: BLE001
            return ConnectorQueryResult(
                success=False,
                source="rest_api",
                query_used=f"{method} {url}",
                error=str(exc),
                execution_ms=int((time.monotonic() - started) * 1000),
            )

        records = payload if isinstance(payload, list) else [payload]
        is_row_shaped = all(isinstance(r, dict) for r in records)
        data = records if is_row_shaped else None

        from app.tools.connectors.phi_redacting import transform_rows_for_llm_narration

        try:
            if is_row_shaped:
                narration_records = await transform_rows_for_llm_narration(ctx, self.connector_type, records)
                narration_json = json.dumps(narration_records)
            else:
                # Not a flat list of objects (e.g. a bare scalar/array response) — no per-column
                # policy can key off it, so there's nothing for transform_rows_for_llm_narration to
                # resolve. Fall back to the same regex backstop `PhiRedactingConnector` itself uses
                # for narrative text, rather than sending this shape through unexamined.
                narration_json = redact_free_text(json.dumps(payload))
            answer = await router.generate(
                f"Answer this question using only the JSON data below, concisely. Some values may "
                f"already be de-identified tokens or generalized (e.g. a token starting with "
                f"'phi_tok_', or a birth year instead of a full date) rather than original "
                f"values — treat them as opaque/approximate, do not claim to know the real value.\n"
                f"Question: {natural_language_query}\nJSON: {narration_json[:6000]}",
                task=TaskType.REASONING,
                temperature=0.0,
            )
        except Exception:  # noqa: BLE001 — the call itself still succeeded; degrade the summary only
            answer = f"Retrieved {len(records)} record(s) from {endpoint['name']}."

        return ConnectorQueryResult(
            success=True,
            answer=answer,
            data=data,
            row_count=len(records),
            query_used=f"{method} {url}",
            confidence=0.6,  # heuristic: LLM-picked endpoint/params, not a verified query plan
            execution_ms=int((time.monotonic() - started) * 1000),
            source="rest_api",
        )

    async def test_connection(self, ctx: ConnectorContext) -> bool:
        try:
            resolved = await self._credentials.resolve(ctx.tenant_id, connection_id=ctx.connection_id)
            return bool(resolved.config.get("base_url"))
        except Exception:
            return False

    async def plan_mutation(self, instruction: str, ctx: ConnectorContext) -> MutationPlan:
        """Builds a proposed state-changing call — LLM picks among the tenant's registered
        *non-GET* endpoints and fills in params, but nothing is sent over the network here. The
        network call happens only in `execute_mutation`, only after a human approves the plan
        this method returns (see graph/nodes/action_agent.py + governance_gate.py)."""
        _, base_url, endpoints = await self._resolve_base_and_endpoints(ctx)
        mutating = [e for e in endpoints if e.get("method", "GET").upper() != "GET"]
        if not mutating:
            raise RuntimeError(
                "This tenant's rest_api connection has no registered state-changing (non-GET) "
                "endpoints — nothing for an action request to do."
            )

        from app.providers.model_router import get_model_router

        router = get_model_router()
        raw = await router.chat(
            [
                {"role": "system", "content": _MUTATION_PLAN_SYSTEM_PROMPT.format(endpoints=json.dumps(mutating))},
                {"role": "user", "content": instruction},
            ],
            task=TaskType.EXTRACTION,
            temperature=0.0,
        )
        plan = json.loads(raw)
        endpoint = next(e for e in mutating if e["name"] == plan["endpoint"])
        return MutationPlan(
            endpoint_name=endpoint["name"],
            method=endpoint.get("method", "POST").upper(),
            url=base_url.rstrip("/") + endpoint["path"],
            params=plan.get("params") or {},
            summary=str(plan.get("summary") or f"{endpoint['method']} {endpoint['path']}"),
        )

    async def execute_mutation(self, plan: dict[str, Any], ctx: ConnectorContext) -> ConnectorQueryResult:
        """Takes the plain dict form (as stored on ToolCall.output/proposed_action, round-tripped
        through JSON across the approval pause) rather than a MutationPlan instance — keeps
        governance_gate.py connector-agnostic; it never needs to import a connector-specific plan
        type to resume one (see reporting.py's execute_mutation for the same pattern).

        The only place this connector ever sends a non-GET request — called exactly once,
        exactly after approval, by governance_gate_node's resume path."""
        plan = MutationPlan.model_validate(plan)
        started = time.monotonic()
        resolved = await self._credentials.resolve(ctx.tenant_id, connection_id=ctx.connection_id)
        headers = self._auth_headers(resolved)
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.request(plan.method, plan.url, json=plan.params, headers=headers)
                resp.raise_for_status()
                payload = resp.json() if resp.content else None
        except Exception as exc:  # noqa: BLE001
            return ConnectorQueryResult(
                success=False,
                source="rest_api",
                query_used=f"{plan.method} {plan.url}",
                error=str(exc),
                execution_ms=int((time.monotonic() - started) * 1000),
            )

        return ConnectorQueryResult(
            success=True,
            answer=f"Done — {plan.summary}",
            data=[payload] if isinstance(payload, dict) else (payload if isinstance(payload, list) else None),
            row_count=1 if payload else 0,
            query_used=f"{plan.method} {plan.url}",
            confidence=1.0,
            execution_ms=int((time.monotonic() - started) * 1000),
            source="rest_api",
        )
