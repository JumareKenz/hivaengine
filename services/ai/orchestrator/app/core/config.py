from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class OrchestratorSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ENVIRONMENT: str = Field(default="development", pattern="^(development|staging|production)$")
    PORT: int = 8700
    DEBUG: bool = False

    # Internal service-to-service auth — same header/pattern chatbot_platform's
    # event_emitter.py and admin_chat's connection_manager.py already use.
    INTERNAL_BRIDGE_SECRET: str | None = None

    # Existing services this orchestrator calls into as tools, never reimplements.
    ADMIN_CHAT_BASE_URL: str = "http://127.0.0.1:8001"
    CHATBOT_PLATFORM_BASE_URL: str = "http://127.0.0.1:8400"
    SUPER_ADMIN_BASE_URL: str = "http://127.0.0.1:8600"

    # Dev-only fallback so a single known org can be exercised locally without wiring the
    # full tenant->API-key resolution path yet (see app/tools/connectors/universal_sql.py).
    ADMIN_CHAT_DEV_API_KEY: str | None = None

    REDIS_URL: str = "redis://localhost:6379/5"

    # Event bus (shared/fabric/adapters/events.py). Unset by default and that is deliberate: with no
    # NATS_URL the service behaves exactly as it did before the event bus existed (see
    # app/fabric/events.py). Set to nats://nats:4222 under docker-compose, or nats://localhost:4222
    # when running the broker locally.
    NATS_URL: str | None = None
    NATS_STREAM_NAME: str = "HIVA_EVENTS"

    # Observability (shared/fabric/observability). Tracing degrades to a no-op with no endpoint
    # configured, so spans are created but not exported and adding a collector later is config-only.
    OTEL_EXPORTER_OTLP_ENDPOINT: str | None = None
    LOG_JSON: bool = True

    ALLOWED_ORIGINS: list[str] = ["http://localhost:3000"]

    HTTP_TIMEOUT_SECONDS: float = 30.0

    # RC1 review (docs/platform/RC1-REVIEW.md §1): the capability invoke route — the one that can
    # trigger real LLM calls, cross-service HTTP, and PHI processing — had no rate limiting at
    # all. Keyed per-tenant (see app/api/v2/capabilities.py's use of these), not per-IP, since the
    # thing worth bounding is one tenant's cost/load, not one network address's.
    CAPABILITY_INVOKE_RATE_LIMIT_PER_MINUTE: float = 60.0
    CAPABILITY_INVOKE_RATE_LIMIT_BURST: int = 20

    # Same reasoning as CAPABILITY_INVOKE_RATE_LIMIT_* above, keyed per (tenant, workflow_name):
    # executing a workflow triggers several capability invocations at once, so its own bucket is
    # deliberately tighter than a single capability invoke's.
    WORKFLOW_EXECUTE_RATE_LIMIT_PER_MINUTE: float = 20.0
    WORKFLOW_EXECUTE_RATE_LIMIT_BURST: int = 5

    # Dedicated database — deliberately NOT chatbot_platform's or admin_chat's live DB, so
    # standing up conversation/artifact/connection persistence can never collide with or
    # destabilize tables actively serving production traffic. Same Postgres cluster/host.
    # Runtime app connection — deliberately a lower-privileged role (hiva_orchestrator_app)
    # than whatever owns the tables. Postgres table owners bypass GRANT/REVOKE entirely, so the
    # audit_events append-only guarantee (no UPDATE/DELETE — see the grants migration) is only
    # real if the running app connects as a role that isn't the owner.
    DATABASE_URL: str = "postgresql+asyncpg://hiva_orchestrator_app:hiva_orchestrator_app@localhost:5432/hiva_orchestrator"
    # psycopg (v3) sync driver, connected as the migration/owner role — used only by Alembic
    # (alembic/env.py), never by the running app. No psycopg2 is installed in this venv, so the
    # driver must be named explicitly in the URL.
    DATABASE_URL_SYNC: str = "postgresql+psycopg://hiva:hiva@localhost:5432/hiva_orchestrator"
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 10
    DB_POOL_TIMEOUT: int = 30

    # HIVA Connect migration (BAA-covered AWS environment): phi_tenant_keys and phi_token_vault
    # now live on a separate, dedicated Postgres instance there, not in this service's own
    # hiva_orchestrator database above. No safe default like DATABASE_URL's local-dev one exists
    # here (there is no local equivalent of a second, external, BAA-covered database), so this is
    # None until explicitly configured — app/core/phi_vault_database.py fails closed (raises)
    # rather than falling back to writing PHI into hiva_orchestrator if this is unset.
    PHI_VAULT_DATABASE_URL: str | None = None

    # Symmetric key (Fernet, url-safe base64, 32 bytes) for encrypting connector secrets
    # (API tokens, DB passwords for connections the orchestrator owns directly — as opposed to
    # connections admin_chat already manages, which stay encrypted in admin_chat's own store).
    # Generate with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    CONNECTION_CRYPTO_KEY: str | None = None

    # ADR-011: local-fallback KEK for PHI token-vault envelope encryption (app/core/phi_crypto.py).
    # Plain base64 of 32 random bytes — NOT a Fernet key (phi_crypto.py does its own AES-GCM
    # framing directly, matching chatbot_platform/admin_chat's MASTER_ENCRYPTION_KEY shape, not
    # CONNECTION_CRYPTO_KEY's Fernet shape). Used whenever VAULT_ROLE_ID/VAULT_SECRET_ID below
    # aren't both set, and permanently for any tenant key wrapped before Vault was configured.
    # Generate with: python -c "import os, base64; print(base64.b64encode(os.urandom(32)).decode())"
    PHI_MASTER_ENCRYPTION_KEY: str | None = None

    # ADR-011: real Vault Transit-backed KEK for PHI key wrapping — same AppRole pattern already
    # proven by chatbot_platform/admin_chat's own Vault access (shared/auth/vault_transit_signer.py,
    # shared/auth/vault_transit_client.py), scoped to its own least-privilege policy
    # (hiva-orchestrator-phi: transit/{keys,encrypt,decrypt}/hiva-phi-* only — no access to any other
    # tenant's/service's transit key). Both left unset means local-fallback (PHI_MASTER_ENCRYPTION_KEY
    # above) stays fully in effect — this is additive, not a replacement.
    VAULT_ADDR: str | None = None
    VAULT_CACERT: str | None = None
    VAULT_ROLE_ID: str | None = None
    VAULT_SECRET_ID: str | None = None
    VAULT_TRANSIT_MOUNT: str = "transit"

    # Phase B: hard cap on an uploaded CSV's size (POST /api/v2/data/uploads), enforced by reading
    # at most this many bytes before rejecting — the whole file is held in memory (matching
    # chatbot_platform's own document-upload precedent; no object storage layer exists in this
    # platform), so this is a real memory-safety bound, not just a UX nicety.
    MAX_TABULAR_UPLOAD_SIZE_MB: int = 20

    # Real JWT verification (shared/auth) — see app/core/auth.py. Same key path and issuer
    # convention already used by admin_chat and chatbot_platform (their app/core/config.py):
    # RS256, verification-only (no private key/Vault access needed here — that's the issuer's
    # job, chatbot_platform via Vault Transit).
    JWT_ALGORITHM: str = "RS256"
    JWT_PUBLIC_KEY_PATH: str = "/opt/hiva/keys/jwt-public.pem"
    JWT_ISSUER: str = "hiva-auth"

    # PHI resolution ticket signing (HIVA Connect migration, reidentification path). Deliberately
    # a SEPARATE RS256 keypair from JWT_PUBLIC_KEY_PATH above, not the same one — this service has
    # no signing access to chatbot_platform's login-token key by design (phi_crypto.py's Vault
    # policy is scoped away from hiva-jwt-signing on purpose), and mixing a ticket-issuance trust
    # boundary into the same key that authenticates real user sessions would be a worse design even
    # if it were possible. This orchestrator holds the PRIVATE half (signs tickets); the standalone
    # resolver service on the HIVA Connect EC2 host holds only the PUBLIC half (verifies them) —
    # never a secret, safe to distribute. Generate with:
    #   openssl genrsa -out phi-ticket-private.pem 2048
    #   openssl rsa -in phi-ticket-private.pem -pubout -out phi-ticket-public.pem
    PHI_TICKET_SIGNING_PRIVATE_KEY_PATH: str | None = None
    PHI_TICKET_ISSUER: str = "hiva-orchestrator-phi-ticket"
    PHI_TICKET_TTL_SECONDS: int = 60
    """Short by design — a ticket is single-use (enforced by the resolver's jti table) AND
    time-boxed; the window either property alone would need to cover is the same, so both apply."""

    # Base URL of the standalone PHI resolver service (runs on the HIVA Connect EC2 host, alongside
    # its Postgres) — handed back to callers of data.reidentify/data.resolve_provider_names as
    # `resolve_url` so the CLIENT redeems the ticket directly against it. This orchestrator never
    # calls this URL itself; it only ever mints tickets for someone else to redeem there.
    PHI_RESOLVER_BASE_URL: str | None = None

    @property
    def CHECKPOINTER_DSN(self) -> str:
        """AsyncPostgresSaver drives psycopg directly (not SQLAlchemy), so it needs a bare
        `postgresql://` DSN rather than the `+asyncpg`-tagged URL the ORM engine uses. Runs as
        the least-privileged app role — see app/main.py's lifespan for why."""
        return self.DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://", 1)

    @property
    def CHECKPOINTER_SETUP_DSN(self) -> str:
        """Owner-role DSN, used only once by scripts/setup_checkpointer.py to create the
        checkpoint tables — `.setup()` issues CREATE TABLE, which hiva_orchestrator_app is
        deliberately not granted (see the grants migration)."""
        return self.DATABASE_URL_SYNC.replace("postgresql+psycopg://", "postgresql://", 1)


@lru_cache
def get_settings() -> OrchestratorSettings:
    return OrchestratorSettings()


settings = get_settings()
