"""
A generic connector for a tenant's FHIR server — no assumptions about which resource types matter
to a given tenant beyond what its own live CapabilityStatement declares. Modeled directly on
rest_api.py (the closest existing analog: resolve connection config/secret, LLM-plan which real
endpoint/params answer a question, real httpx call, LLM summarize) — the one genuinely new piece is
`_flatten_resource`, needed because `ConnectorQueryResult.data` must be a flat list of dicts (see
its own docstring) and the Composition Engine's placeholder resolution
(shared/fabric/composition/engine.py's `_resolve_dotted`) only walks dict keys, never list indices,
so a raw nested `Bundle.entry[].resource.code.coding[0].system` path could never be referenced from
a workflow step's `input` template otherwise.

`fhir.resources` (the typed HL7 reference library) was confirmed installable in this venv but is
deliberately NOT used — this connector only needs to read/build plain JSON dicts (a
CapabilityStatement, a Bundle), the same level rest_api.py already operates at for arbitrary JSON;
a full typed resource model would be more machinery than this connector's actual job requires.
"""

import json
import time
from typing import Any, ClassVar

import httpx

from app.providers.task_types import TaskType
from app.tools.connectors.base import (
    ConnectorContext,
    ConnectorQueryResult,
    SchemaDescriptor,
    SchemaEntity,
)
from app.tools.connectors.credential_resolver import ConnectionCredentialResolver, ResolvedConnection

_MAX_SCHEMA_ENTITIES = 150
"""Safety cap on how many resource types fetch_schema reports — the full R4 base resource list is
146 (confirmed live against the real public HAPI FHIR server, which declares all of them
search-type-queryable), so this comfortably covers a standard server while still bounding a
pathological one with thousands of custom resource types. Deliberately NOT a small round number
like the earlier draft's 40 — that silently truncated the (roughly alphabetical) real list before
ever reaching common resource types like Observation/Patient, a real bug caught live during this
increment's own E2E verification, not a hypothetical."""

_RESULT_PAGE_SIZE = 20
"""Bounds each query() call's real _count param — a demo/public server can hold tens of thousands
of resources; this connector answers one question, not a bulk export."""

_FHIR_SYSTEM_TO_HIVA: dict[str, str] = {
    "http://hl7.org/fhir/sid/icd-10-cm": "icd10cm",
    "http://hl7.org/fhir/sid/icd-10": "icd10cm",  # generic ICD-10 URI many demo servers use loosely
    "http://www.icd10data.com/icd10pcs": "icd10pcs",
    "http://loinc.org": "loinc",
}
"""Real FHIR canonical system URIs -> hiva_cdi's own short system names (terminology_icd10loinc.py).
An unrecognized system is left as None, never guessed — a wrong guess would silently corrupt a
downstream cdi.terminology_lookup call with the wrong system."""

_PLAN_SYSTEM_PROMPT = """You are choosing which FHIR resource type answers a user's question, and \
what search parameters to send. Available resource types and their real search parameters (JSON): \
{entities}

Respond with ONLY a JSON object, no prose: {{"resource_type": "<one of the resource type names \
above>", "params": {{...search params as key/value strings...}}}}"""


def _flatten_resource(resource: dict[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = {
        "resource_type": resource.get("resourceType"),
        "id": resource.get("id"),
    }
    coding = ((resource.get("code") or {}).get("coding") or [])
    if coding:
        first = coding[0]
        system = first.get("system")
        row["code_system"] = system
        row["code"] = first.get("code")
        row["display"] = first.get("display")
        row["hiva_system"] = _FHIR_SYSTEM_TO_HIVA.get(system) if system else None
    subject_ref = (resource.get("subject") or {}).get("reference")
    if subject_ref:
        row["subject"] = subject_ref
    return row


class FhirConnector:
    connector_type: ClassVar[str] = "fhir"

    def __init__(self, credential_resolver: ConnectionCredentialResolver | None = None) -> None:
        self._credentials = credential_resolver or ConnectionCredentialResolver(connector_type="fhir")

    async def _resolve_base(self, ctx: ConnectorContext) -> tuple[ResolvedConnection, str]:
        resolved = await self._credentials.resolve(ctx.tenant_id, connection_id=ctx.connection_id)
        base_url = resolved.config.get("base_url")
        if not base_url:
            raise RuntimeError("This tenant's fhir connection is missing 'base_url' in its config.")
        return resolved, base_url

    def _auth_headers(self, resolved: ResolvedConnection) -> dict[str, str]:
        if not resolved.secret:
            return {}
        header_name = resolved.config.get("auth_header_name", "Authorization")
        scheme = resolved.config.get("auth_scheme", "Bearer")
        value = f"{scheme} {resolved.secret}".strip() if scheme else resolved.secret
        return {header_name: value}

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor:
        resolved, base_url = await self._resolve_base(ctx)
        headers = self._auth_headers(resolved)
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(base_url.rstrip("/") + "/metadata", headers=headers)
            resp.raise_for_status()
            capability_statement = resp.json()

        entities: list[SchemaEntity] = []
        for rest_block in capability_statement.get("rest") or []:
            for resource in rest_block.get("resource") or []:
                interactions = {i.get("code") for i in resource.get("interaction") or []}
                if "search-type" not in interactions:
                    continue
                fields = [
                    {"name": sp.get("name", ""), "type": sp.get("type", "string"), "description": sp.get("documentation", "")}
                    for sp in resource.get("searchParam") or []
                ]
                entities.append(
                    SchemaEntity(
                        name=resource["type"],
                        description=f"FHIR {resource['type']} resource (search-type queryable)",
                        fields=fields,
                    )
                )
                if len(entities) >= _MAX_SCHEMA_ENTITIES:
                    break
            if len(entities) >= _MAX_SCHEMA_ENTITIES:
                break

        return SchemaDescriptor(
            connector_type=self.connector_type,
            entities=entities,
            raw={"fhir_version": capability_statement.get("fhirVersion")},
        )

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
        started = time.monotonic()
        try:
            resolved, base_url = await self._resolve_base(ctx)
            schema = await self.fetch_schema(ctx)
        except Exception as exc:  # noqa: BLE001 — surfaced as a normal query failure, not a crash
            return ConnectorQueryResult(success=False, source="fhir", error=str(exc))

        if not schema.entities:
            return ConnectorQueryResult(
                success=False,
                source="fhir",
                error="This tenant's FHIR server declares no search-type-queryable resource types.",
                execution_ms=int((time.monotonic() - started) * 1000),
            )

        entities_json = [{"name": e.name, "fields": [f["name"] for f in e.fields]} for e in schema.entities]

        # Deferred import: mirrors rest_api.py — keeps this module importable/testable without the
        # full shared LLM stack installed.
        from app.providers.model_router import get_model_router

        router = get_model_router()
        try:
            plan_raw = await router.chat(
                [
                    {"role": "system", "content": _PLAN_SYSTEM_PROMPT.format(entities=json.dumps(entities_json))},
                    {"role": "user", "content": natural_language_query},
                ],
                task=TaskType.EXTRACTION,
                temperature=0.0,
            )
            plan = json.loads(plan_raw)
            resource_type = plan["resource_type"]
            if resource_type not in {e.name for e in schema.entities}:
                raise ValueError(f"LLM chose an unknown resource type {resource_type!r}")
            params = dict(plan.get("params") or {})
        except Exception as exc:  # noqa: BLE001
            return ConnectorQueryResult(
                success=False,
                source="fhir",
                error=f"Could not resolve which FHIR resource type answers this question: {exc!r}",
                execution_ms=int((time.monotonic() - started) * 1000),
            )

        params["_count"] = str(_RESULT_PAGE_SIZE)
        url = base_url.rstrip("/") + "/" + resource_type
        headers = self._auth_headers(resolved)

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.get(url, params=params, headers=headers)
                resp.raise_for_status()
                payload = resp.json()
        except Exception as exc:  # noqa: BLE001
            return ConnectorQueryResult(
                success=False,
                source="fhir",
                query_used=f"GET {url}",
                error=str(exc),
                execution_ms=int((time.monotonic() - started) * 1000),
            )

        if payload.get("resourceType") == "OperationOutcome":
            issues = "; ".join(
                i.get("diagnostics") or i.get("details", {}).get("text", "unknown issue")
                for i in payload.get("issue") or []
            )
            return ConnectorQueryResult(
                success=False,
                source="fhir",
                query_used=f"GET {url}",
                error=f"FHIR server returned an OperationOutcome: {issues or 'no detail'}",
                execution_ms=int((time.monotonic() - started) * 1000),
            )

        entries = payload.get("entry") or []
        rows = [_flatten_resource(e["resource"]) for e in entries if e.get("resource")]

        from app.tools.connectors.phi_redacting import transform_rows_for_llm_narration

        try:
            narration_rows = await transform_rows_for_llm_narration(ctx, self.connector_type, rows)
            answer = await router.generate(
                f"Answer this question using only the data below, concisely. Some values may "
                f"already be de-identified tokens or generalized (e.g. a token starting with "
                f"'phi_tok_', or a birth year instead of a full date) rather than original "
                f"values — treat them as opaque/approximate, do not claim to know the real value.\n"
                f"Question: {natural_language_query}\nData: {json.dumps(narration_rows)[:6000]}",
                task=TaskType.REASONING,
                temperature=0.0,
            )
        except Exception:  # noqa: BLE001 — the call itself still succeeded; degrade the summary only
            answer = f"Retrieved {len(rows)} {resource_type} record(s)."

        return ConnectorQueryResult(
            success=True,
            answer=answer,
            data=rows,
            row_count=len(rows),
            query_used=f"GET {url}",
            confidence=0.6,  # heuristic: LLM-picked resource type/params, not a verified query plan
            execution_ms=int((time.monotonic() - started) * 1000),
            source="fhir",
        )

    async def test_connection(self, ctx: ConnectorContext) -> bool:
        try:
            resolved, base_url = await self._resolve_base(ctx)
            headers = self._auth_headers(resolved)
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(base_url.rstrip("/") + "/metadata", headers=headers)
                resp.raise_for_status()
                return resp.json().get("resourceType") == "CapabilityStatement"
        except Exception:
            return False
