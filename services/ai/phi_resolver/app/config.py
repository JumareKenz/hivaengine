from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ResolverSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ENVIRONMENT: str = Field(default="production", pattern="^(development|staging|production)$")
    PORT: int = 8001
    DEBUG: bool = False

    # This box's own Postgres — HIVA Connect's real instance, colocated on this same EC2 host, so
    # this is genuinely `localhost` here (unlike the orchestrator's PHI_VAULT_DATABASE_URL, which
    # reaches it over the network from Contabo). Same phi_token_vault/phi_tenant_keys tables, same
    # schema — this service is a second reader/decrypter of data the orchestrator's tokenize path
    # still writes to over the network exactly as before; nothing about the write path changes.
    DATABASE_URL: str = "postgresql+asyncpg://hivaconnect_app:CHANGEME@localhost:5432/hivaconnect"
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 10
    DB_POOL_TIMEOUT: int = 30

    # Verifies tickets minted by the orchestrator (app/core/phi_ticket.py there). PUBLIC key only
    # — never a secret, safe to have on this box. Must match PHI_TICKET_ISSUER on the orchestrator
    # exactly, or every ticket will fail issuer verification.
    PHI_TICKET_PUBLIC_KEY_PATH: str = "/opt/hiva/keys/phi-ticket-public.pem"
    PHI_TICKET_ISSUER: str = "hiva-orchestrator-phi-ticket"

    # ADR-011 envelope encryption — same scheme, same key material shape as the orchestrator's
    # phi_crypto.py, because this service now performs the decrypt half of the SAME encryption
    # scheme the orchestrator's tokenize path still performs the encrypt half of. Both need Vault
    # access (or the local-fallback master key) for the identical reason: unwrapping a tenant's
    # DEK to do their own half of the work. Recommended: a SEPARATE AppRole for this service
    # (e.g. hiva-phi-resolver), scoped to the identical transit/{keys,encrypt,decrypt}/hiva-phi-*
    # policy the orchestrator's hiva-orchestrator-phi role already has — not required to be the
    # same AppRole, just needs the same policy scope, so either box's credentials can be revoked
    # independently if compromised.
    PHI_MASTER_ENCRYPTION_KEY: str | None = None
    VAULT_ADDR: str | None = None
    VAULT_CACERT: str | None = None
    VAULT_ROLE_ID: str | None = None
    VAULT_SECRET_ID: str | None = None
    VAULT_TRANSIT_MOUNT: str = "transit"

    # The browser (or whatever holds the ticket) calls this service directly — CORS must allow
    # the actual frontend origin(s). No default of "*": an unconfigured value should fail loudly
    # via an empty allowlist, not silently accept every origin.
    ALLOWED_ORIGINS: list[str] = []


@lru_cache
def get_settings() -> ResolverSettings:
    return ResolverSettings()


settings = get_settings()
