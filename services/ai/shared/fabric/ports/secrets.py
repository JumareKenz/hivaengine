"""
Per-tenant credential resolution as a port.

Mirrors the orchestrator's existing `ConnectionCredentialResolver.resolve(tenant_id)` ->
`ResolvedConnection(secret, config)` (app/tools/connectors/credential_resolver.py), which already
does the real work: reads the tenant's registered connection row and decrypts the Fernet-encrypted
secret. Restating it as a port lets a capability declare "I need this tenant's credential for
system X" without importing the orchestrator's persistence layer.

A capability never sees where the secret came from — a Postgres row, Vault, or an env var in local
development — which is what allows the same capability to run in a host with a different secrets
backend without modification.
"""

from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field


class ResolvedSecret(BaseModel):
    """Field-compatible with the orchestrator's `ResolvedConnection`, so the adapter is a rename
    rather than a translation."""

    secret: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    """Non-sensitive connection settings that travel with the secret (base URL, default recipients,
    database name). Separated from `secret` so the config half can be logged and the secret half
    cannot."""

    def require_secret(self, purpose: str) -> str:
        """Fail with a message that tells an operator what to configure, rather than letting a None
        propagate into an upstream call and surface as an opaque 401 later."""
        if not self.secret:
            raise ValueError(f"No credential configured for this tenant ({purpose}).")
        return self.secret


@runtime_checkable
class SecretResolver(Protocol):
    async def resolve(self, tenant_id: str, key: str) -> ResolvedSecret:
        """`key` names which credential — matching the orchestrator's `connector_type` convention
        (`universal_sql`, `reporting`, `claimify`). Returns an empty ResolvedSecret rather than
        raising when nothing is configured; deciding whether absence is fatal belongs to the caller,
        since a capability may have a legitimate unauthenticated fallback."""
        ...
