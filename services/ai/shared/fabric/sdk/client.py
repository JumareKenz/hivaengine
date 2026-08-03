"""
Typed async client for the capability surface.

Generated *against the descriptors the server publishes*, not against a hand-maintained copy of them:
`describe()` returns the same JSON Schema the host validates with, so `validate_payload()` catches
locally exactly what the server would reject remotely. There is one definition of every contract in
the system, and this client reads it rather than restating it — so an SDK/server mismatch is not a
class of bug that can occur here.

Deliberately thin. It is a typed convenience over one uniform HTTP surface, not a second place where
platform semantics live: it enforces no permissions, writes no audit, and interprets no capability
payloads. All of that belongs to the host, which is the only component positioned to do it correctly.
"""

from typing import Any

import httpx

from shared.fabric.composition.composer import WorkflowResult
from shared.fabric.composition.errors import (
    InvalidWorkflowGraph,
    WorkflowError,
    WorkflowNotFound,
    WorkflowValidationFailed,
    WorkflowVersionNotFound,
)
from shared.fabric.contracts import (
    CapabilityError,
    CapabilityNotFound,
    CapabilityResult,
    CapabilityUnavailable,
    InvalidCapabilityInput,
    PermissionDenied,
)

_ERROR_BY_CODE: dict[str, type[CapabilityError]] = {
    "capability_not_found": CapabilityNotFound,
    "capability_version_not_found": CapabilityNotFound,
    "invalid_input": InvalidCapabilityInput,
    "permission_denied": PermissionDenied,
    "capability_unavailable": CapabilityUnavailable,
}

_WORKFLOW_ERROR_BY_CODE: dict[str, type[WorkflowError]] = {
    "workflow_not_found": WorkflowNotFound,
    "workflow_version_not_found": WorkflowVersionNotFound,
    "invalid_workflow_graph": InvalidWorkflowGraph,
    "workflow_validation_failed": WorkflowValidationFailed,
}


class CapabilityHandle:
    """A bound name/version pair, so a caller writes `client.capability("data.query")` once."""

    def __init__(self, client: "HivaClient", name: str, version: str | None = None) -> None:
        self._client = client
        self._name = name
        self._version = version

    async def describe(self) -> dict[str, Any]:
        return await self._client.describe(self._name, self._version)

    async def health(self) -> dict[str, Any]:
        return await self._client.health(self._name, self._version)

    async def invoke(self, payload: dict[str, Any] | None = None, **kwargs: Any) -> CapabilityResult:
        return await self._client.invoke(self._name, payload, version=self._version, **kwargs)

    async def validate_payload(self, payload: dict[str, Any]) -> list[str]:
        """Checks a payload against the *server's own* published schema before sending it.

        Returns a list of problems, empty when valid. Requires `jsonschema`; without it this returns
        an empty list rather than raising, because a missing optional dependency must not make a
        client refuse to send requests the server would have accepted. Server-side validation is the
        authority either way — this only shortens the feedback loop.
        """
        try:
            import jsonschema
        except ImportError:
            return []

        schema = (await self.describe()).get("input_schema", {})
        validator = jsonschema.Draft202012Validator(schema)
        return [f"{'.'.join(str(p) for p in e.path) or '<root>'}: {e.message}" for e in validator.iter_errors(payload)]


class HivaClient:
    """Async client for a HIVA capability host.

    Usage:
        async with HivaClient("https://api.hiva.chat", token=jwt) as client:
            for descriptor in await client.list_capabilities():
                print(descriptor["name"], descriptor["version"])

            result = await client.capability("claimify.vet_claim").invoke({"claim_id": "CLM-1"})
    """

    def __init__(
        self,
        base_url: str,
        *,
        token: str,
        timeout: float = 60.0,
        correlation_id: str | None = None,
    ) -> None:
        headers = {"Authorization": f"Bearer {token}"}
        if correlation_id:
            # Lets a caller stitch their own request id to HIVA's audit rows, logs and events —
            # the server adopts this rather than minting its own.
            headers["X-Correlation-ID"] = correlation_id
        self._client = httpx.AsyncClient(base_url=base_url.rstrip("/"), headers=headers, timeout=timeout)

    async def __aenter__(self) -> "HivaClient":
        return self

    async def __aexit__(self, *_exc) -> None:
        await self.close()

    async def close(self) -> None:
        await self._client.aclose()

    def capability(self, name: str, version: str | None = None) -> CapabilityHandle:
        return CapabilityHandle(self, name, version)

    async def list_capabilities(self, *, include_deprecated: bool = False) -> list[dict[str, Any]]:
        """Only what this token may actually invoke — the server filters by role."""
        response = await self._client.get(
            "/api/v2/capabilities", params={"include_deprecated": include_deprecated}
        )
        return self._unwrap(response)

    async def describe(self, name: str, version: str | None = None) -> dict[str, Any]:
        response = await self._client.get(f"/api/v2/capabilities/{name}", params=self._version_params(version))
        return self._unwrap(response)

    async def health(self, name: str, version: str | None = None) -> dict[str, Any]:
        response = await self._client.get(
            f"/api/v2/capabilities/{name}/health", params=self._version_params(version)
        )
        return self._unwrap(response)

    async def diagnostics(self) -> dict[str, Any]:
        return self._unwrap(await self._client.get("/health/diagnostics"))

    async def invoke(
        self,
        name: str,
        payload: dict[str, Any] | None = None,
        *,
        version: str | None = None,
        options: dict[str, Any] | None = None,
        connection_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> CapabilityResult:
        body: dict[str, Any] = {"payload": payload or {}}
        if options:
            body["options"] = options
        if connection_id:
            body["connection_id"] = connection_id
        if idempotency_key:
            body["idempotency_key"] = idempotency_key
        if version:
            body["version"] = version

        response = await self._client.post(f"/api/v2/capabilities/{name}/invoke", json=body)
        return CapabilityResult.model_validate(self._unwrap(response))

    async def list_workflows(self) -> list[dict[str, Any]]:
        return self._unwrap(await self._client.get("/api/v2/workflows"))

    async def describe_workflow(self, name: str, version: str | None = None) -> dict[str, Any]:
        response = await self._client.get(f"/api/v2/workflows/{name}", params=self._version_params(version))
        return self._unwrap(response)

    async def validate_workflow(self, name: str, version: str | None = None) -> dict[str, Any]:
        """Builds an execution plan for this token's own context without running anything —
        reports exactly what this caller could execute, mirroring `describe()`'s pre-flight role."""
        body: dict[str, Any] = {"name": name}
        if version:
            body["version"] = version
        response = await self._client.post("/api/v2/workflows/validate", json=body)
        return self._unwrap(response)

    async def execute_workflow(
        self,
        name: str,
        variables: dict[str, Any] | None = None,
        *,
        version: str | None = None,
        connection_id: str | None = None,
    ) -> WorkflowResult:
        body: dict[str, Any] = {"name": name, "variables": variables or {}}
        if version:
            body["version"] = version
        if connection_id:
            body["connection_id"] = connection_id

        response = await self._client.post("/api/v2/workflows/execute", json=body)
        return WorkflowResult.model_validate(self._unwrap(response))

    @staticmethod
    def _version_params(version: str | None) -> dict[str, str]:
        return {"version": version} if version else {}

    @staticmethod
    def _unwrap(response: httpx.Response) -> Any:
        """Re-raises the server's typed failure as the *same* exception class locally.

        So `except PermissionDenied` works identically whether a capability was invoked in-process or
        over HTTP — which is what makes the SDK a genuine view of the platform rather than a separate
        error vocabulary a caller has to learn twice.
        """
        if response.is_success:
            return response.json()

        try:
            detail = response.json().get("detail", {})
        except Exception:
            detail = {}

        if isinstance(detail, dict) and detail.get("code"):
            code = detail["code"]
            # Workflow codes and capability codes are disjoint strings (see errors.py's
            # module docstrings), so checking workflow first and falling back to capability
            # never picks the wrong hierarchy — a generic CapabilityError is the last resort for
            # a genuinely unrecognised code, same as before this method knew about workflows.
            error_cls = _WORKFLOW_ERROR_BY_CODE.get(code) or _ERROR_BY_CODE.get(code, CapabilityError)
            raise error_cls(detail.get("message", "Request failed."), **(detail.get("details") or {}))

        response.raise_for_status()
        return None
