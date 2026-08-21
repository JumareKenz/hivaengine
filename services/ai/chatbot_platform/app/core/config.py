"""
Chatbot Platform Configuration
Loads all settings from environment variables.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, field_validator
from typing import Optional, List
from pathlib import Path


class PlatformSettings(BaseSettings):
    """Chatbot Platform configuration."""

    # Service
    SERVICE_NAME: str = "chatbot-platform"
    ENVIRONMENT: str = Field(default="development", pattern="^(development|staging|production)$")
    LOG_LEVEL: str = Field(default="INFO", pattern="^(DEBUG|INFO|WARNING|ERROR|CRITICAL)$")
    DEBUG: bool = False
    HOST: str = "0.0.0.0"
    PORT: int = 8400

    # Database (PostgreSQL + pgvector)
    DATABASE_URL: str = Field(
        default="postgresql+asyncpg://hiva:hiva@localhost:5432/chatbot_platform",
        description="Async PostgreSQL connection string",
    )
    DATABASE_URL_SYNC: str = Field(
        default="postgresql://hiva:hiva@localhost:5432/chatbot_platform",
        description="Sync connection string for Alembic migrations",
    )
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_POOL_TIMEOUT: int = 30

    # Redis (Celery broker + rate limiting)
    REDIS_URL: str = "redis://localhost:6379/0"
    CELERY_BROKER_URL: str = "redis://localhost:6379/1"
    CELERY_RESULT_BACKEND: str = "redis://localhost:6379/2"

    # Authentication
    PLATFORM_ADMIN_KEY: str = Field(
        default="changeme-platform-key",
        description="Master key for platform admin operations",
    )

    # Paystack — used only to verify webhook signatures (HMAC-SHA512 over the raw body).
    # Never previously configured: the webhook handler had no signature check at all before this.
    PAYSTACK_SECRET_KEY: Optional[str] = Field(
        default=None,
        description="Paystack secret key. Required for /billing/webhooks/paystack to verify "
        "the x-paystack-signature header; the webhook is rejected with 503 if unset.",
    )
    STRIPE_WEBHOOK_SECRET: Optional[str] = Field(
        default=None,
        description="Stripe webhook signing secret. Required for /billing/webhooks/stripe to "
        "verify the Stripe-Signature header; the webhook is rejected with 503 if unset.",
    )
    STRIPE_SECRET_KEY: Optional[str] = Field(
        default=None,
        description="Stripe API secret key (sk_...) — distinct from STRIPE_WEBHOOK_SECRET above; "
        "this one authenticates outbound calls to Stripe's API to actually create a Checkout "
        "Session, not to verify inbound webhooks. Required for POST /billing/topup/stripe.",
    )

    # Lago — async, best-effort usage-event sink for invoicing/reporting only (never the
    # real-time balance gate; see services/ai/shared/hiu/__init__.py). Both optional: usage
    # events are silently skipped, not queued or retried, when either is unset.
    LAGO_API_URL: Optional[str] = Field(default=None, description="Self-hosted Lago API base URL")
    LAGO_API_KEY: Optional[str] = Field(default=None, description="Lago API key")

    # Vault — JWT signing key lives in Vault Transit (exportable=false)
    VAULT_ENABLED: bool = False
    VAULT_ADDR: str = "https://127.0.0.1:8200"
    VAULT_CACERT: Optional[str] = "/opt/vault/tls/vault-cert.pem"
    VAULT_ROLE_ID: Optional[str] = None
    VAULT_SECRET_ID: Optional[str] = None
    VAULT_TRANSIT_KEY: str = "hiva-jwt-signing"
    JWT_PUBLIC_KEY_PATH: str = "/opt/hiva/keys/jwt-public.pem"
    JWT_ISSUER: str = "hiva-auth"
    # Migration window: accept legacy UUID bearer tokens until this ISO date
    JWT_UUID_COMPAT_UNTIL: str = "2026-03-18"

    # LLM Configuration (Groq primary, RunPod fallback)
    OPENROUTER_API_KEY: str = Field(default="", description="Groq API key")
    OPENROUTER_BASE_URL: str = "https://api.groq.com/openai/v1"
    OPENROUTER_MODEL: str = "openai/gpt-oss-120b"

    # Deprecated Groq legacy aliases — kept as fallback aliases
    GROQ_API_KEY: str = Field(default="", description="Deprecated: use OPENROUTER_API_KEY")
    GROQ_API_URL: str = "https://api.groq.com/openai/v1"  # Deprecated alias
    GROQ_MODEL: str = "openai/gpt-oss-120b"  # Deprecated alias

    RUNPOD_API_URL: str = Field(default="", description="RunPod serverless endpoint")
    RUNPOD_API_KEY: str = Field(default="", description="RunPod API key")
    RUNPOD_MODEL: str = "Qwen/Qwen2.5-7B-Instruct"

    # Resend (transactional email — team invites, notifications). Empty key = email_service logs
    # instead of sending, so local/dev runs never need a real account (see email_service.py).
    RESEND_API_KEY: str = Field(default="", description="Resend API key")
    RESEND_FROM_EMAIL: str = Field(default="Hivadox <onboarding@resend.dev>", description="From address for outbound email")
    FRONTEND_BASE_URL: str = Field(default="http://localhost:3000", description="Used to build invite-accept links")

    # Hivadox Upload Manager (Phase 1): the orchestrator owns structured-dataset uploads
    # (CSV/XLSX/XML), this service owns document uploads (PDF/DOCX/TXT) — GET /agency/uploads
    # aggregates both. Same RS256 JWT this service issues verifies directly against the
    # orchestrator's shared public key, so no separate service credential is needed.
    ORCHESTRATOR_BASE_URL: str = Field(default="http://127.0.0.1:8793", description="HIVA orchestrator base URL")

    # Embedding — upgraded to bge-base-en-v1.5 (768-dim, +~8% MTEB recall vs small)
    EMBEDDING_MODEL: str = "BAAI/bge-base-en-v1.5"
    EMBEDDING_DIMENSION: int = 768

    # RAG defaults
    DEFAULT_TEMPERATURE: float = 0.1
    DEFAULT_TOP_K: int = 7
    DEFAULT_MAX_CONTEXT_DOCS: int = 5
    DEFAULT_MIN_CONFIDENCE: float = 0.5
    DEFAULT_MAX_RESPONSE_TOKENS: int = 1024

    # Qdrant vector store
    QDRANT_HOST: str = "localhost"
    QDRANT_PORT: int = 6333

    # Document processing
    MAX_UPLOAD_SIZE_MB: int = 50
    CHUNK_SIZE: int = 1200
    CHUNK_OVERLAP: int = 150

    # Semantic Chunking (Priority 4)
    ENABLE_SEMANTIC_CHUNKING: bool = Field(
        default=True,
        description="Enable semantic chunking with intelligent boundary detection",
    )
    SEMANTIC_CHUNK_TARGET_TOKENS: int = 512  # Target ~512 tokens per chunk
    SEMANTIC_CHUNK_MAX_TOKENS: int = 1024   # Maximum before forced split
    SEMANTIC_SIMILARITY_THRESHOLD: float = 0.75  # Cosine similarity for topic breaks

    # Reranking
    ENABLE_RERANKING: bool = Field(
        default=True,
        description="Enable cross-encoder reranking (BAAI/bge-reranker-v2-m3)",
    )
    RERANKER_MODEL: str = "BAAI/bge-reranker-v2-m3"

    # HyDE: embed a hypothetical answer instead of the raw query (P4)
    ENABLE_HYDE: bool = Field(
        default=True,
        description="Hypothetical Document Embedding: generate a short hypothetical answer "
                    "and embed that for retrieval instead of the raw query.",
    )

    # NLI-Based Grounding — re-enabled (was incorrectly disabled in .env)
    ENABLE_NLI_GROUNDING: bool = Field(
        default=True,
        description="Enable NLI-based grounding verification (semantic entailment)",
    )

    # Shared query classifier migration flag — DISABLED by default.
    # When True, app/safety/query_classifier.py's classify_query() delegates
    # to shared.classification.adapters.classify_for_chatbot_platform instead
    # of running its own regex logic. Return shape is unchanged either way —
    # proven equivalent in shared/tests/test_classification_equivalence.py.
    # See /root/.claude/plans/splendid-conjuring-dream.md ("Milestone 3").
    USE_SHARED_CLASSIFIER: bool = Field(
        default=False,
        description="Delegate query classification to shared.classification instead of the private regex implementation",
    )

    # Shared LLM client migration flag — DISABLED by default. When True,
    # app/services/llm_client.py's call_llm() delegates to
    # shared.llm.SharedLLMClient (same Groq -> RunPod provider chain, plus
    # retry-on-timeout and a circuit breaker per provider) instead of its own
    # implementation. Public signature and error type are unchanged either
    # way. Same pattern as admin_chat's USE_SHARED_LLM_CLIENT (Milestone 2).
    # See /root/.claude/plans/splendid-conjuring-dream.md.
    USE_SHARED_LLM_CLIENT: bool = Field(
        default=False,
        description="Delegate call_llm() to shared.llm.SharedLLMClient instead of the private Groq/RunPod implementation",
    )
    NLI_MODEL: str = "cross-encoder/nli-deberta-v3-base"  # Efficient NLI model
    NLI_ENTAILMENT_THRESHOLD: float = 0.65  # Minimum entailment score
    NLI_BATCH_SIZE: int = 4  # Batch size for efficiency

    # Shadow-mode NLI grounding measurement — DISABLED by default, independent
    # of ENABLE_NLI_GROUNDING. When True, rag_engine.py fires a fire-and-forget
    # comparison of NLI-with-reformat-retry grounding against the real
    # (term-overlap) decision, logged for analysis only — never affects what's
    # actually returned to the user. See splendid-conjuring-dream.md ("Milestone 4").
    SHADOW_NLI_GROUNDING: bool = Field(
        default=False,
        description="Compute NLI grounding (with reformat-retry) in parallel for comparison logging only",
    )
    SHADOW_NLI_GROUNDING_SAMPLE_RATE: float = Field(
        default=0.1,
        description="Fraction of requests to run the shadow NLI grounding check on, when SHADOW_NLI_GROUNDING is enabled",
    )

    # Adaptive retrieval weights - rebalance when keyword match is strong
    ADAPTIVE_RETRIEVAL_WEIGHTS: bool = Field(
        default=True,
        description="Enable adaptive rebalancing of dense/sparse weights when tsvector top score > 0.5",
    )

    # Keyword champion RRF - guarantee high-keyword matches in top 3
    KEYWORD_CHAMPION_RRF: bool = Field(
        default=True,
        description="Enable keyword champion rule: chunks with tsvector score > 0.5 guaranteed in top 3",
    )

    # Rate limiting
    RATE_LIMIT_REQUESTS_PER_MINUTE: int = 60
    RATE_LIMIT_BURST: int = 10

    # CORS — unified with admin_chat origins list
    ALLOWED_ORIGINS: List[str] = Field(default_factory=lambda: [
        "https://hiva.chat",
        "https://admin.hiva.chat",
        "https://api.hiva.chat",
        "https://admin-api.hiva.chat",
        "https://ai.hiva.chat",
        "https://hiva-two.vercel.app",
        "http://localhost:3000",
        "http://localhost:3001",
        "http://localhost:5173",
        "http://localhost:8080",
    ])

    # File storage
    UPLOAD_DIR: Path = Field(default=Path("/tmp/chatbot_platform/uploads"))

    # Org DB connection encryption
    # Set to a base64-encoded 32-byte key when Vault is not available.
    # Generate with: python3 -c "import os,base64; print(base64.b64encode(os.urandom(32)).decode())"
    MASTER_ENCRYPTION_KEY: Optional[str] = Field(
        default=None,
        description="Base64-encoded 32-byte key for local AES-256-GCM DEK wrapping",
    )
    VAULT_TRANSIT_ENCRYPT_KEY: str = Field(
        default="hiva-cred-encrypt",
        description="Vault Transit key name for credential DEK wrapping",
    )

    # Internal event emission to Port 8001
    ADMIN_CHAT_INTERNAL_URL: str = Field(
        default="http://localhost:8001",
        description="Internal base URL for Port 8001 (admin-chat) event notifications",
    )
    EVENT_RETRY_INTERVAL_SECONDS: int = Field(
        default=30,
        description="How often the event retry loop polls for undelivered events",
    )
    EVENT_MAX_RETRIES: int = Field(
        default=3,
        description="Max delivery attempts before an event is dead-lettered",
    )
    EVENT_REDIS_DB: int = Field(
        default=4,
        description="Redis DB index for the event emitter queue (0-15)",
    )

    # Internal service-to-service auth (Port 8400 ↔ Port 8001)
    # Must match INTERNAL_BRIDGE_SECRET in Port 8001's .env.
    INTERNAL_BRIDGE_SECRET: Optional[str] = Field(
        default=None,
        description="Shared secret for internal endpoints (/internal/*). "
                    "Must match the value set in admin-chat .env.",
    )

    # Voice service (Port 8500)
    VOICE_SERVICE_URL: str = Field(
        default="http://localhost:8500",
        description="Internal base URL for Port 8500 (voice service). "
                    "Used for the WS proxy and config endpoint.",
    )

    # WhatsApp Business Cloud API
    WHATSAPP_ACCESS_TOKEN: str = Field(
        default="",
        description="Permanent system user access token from Meta Business Manager",
    )
    WHATSAPP_PHONE_NUMBER_ID: str = Field(
        default="",
        description="WhatsApp Phone Number ID from Meta API Setup page",
    )
    WHATSAPP_VERIFY_TOKEN: str = Field(
        default="",
        description="Webhook verify token set in Meta dashboard (any string you choose)",
    )
    WHATSAPP_APP_SECRET: str = Field(
        default="",
        description="App Secret from Meta App Dashboard → Basic Settings (for HMAC verification)",
    )
    WHATSAPP_CLINICAL_CHATBOT_SLUG: str = Field(
        default="",
        description="Chatbot slug for clinical keyword fast-path routing (skips menu for urgent queries)",
    )
    WHATSAPP_SESSION_TTL_SECONDS: int = Field(
        default=21600,
        description="How long a WhatsApp routing session persists without activity (default 6 hours)",
    )

    # WhatsApp Admin Chat (NL-to-SQL via Port 8001)
    WHATSAPP_ADMIN_STATES: str = Field(
        default="Osun,Zamfara,Rivers,Kogi,Adamawa,FCT,Kaduna,Kano,Sokoto",
        description="Comma-separated list of state names shown in the admin state-selection menu",
    )
    WHATSAPP_ADMIN_AUTH_TTL_SECONDS: int = Field(
        default=300,
        description="Seconds the state-selection prompt stays open before expiring (default 5 min)",
    )
    WHATSAPP_ADMIN_PASSWORD: str = Field(
        default="",
        description="Plaintext admin password for WhatsApp admin chat authentication (set in .env)",
    )
    WHATSAPP_ADMIN_SESSION_TTL_SECONDS: int = Field(
        default=3600,
        description="How long an authenticated admin WhatsApp session stays active (default 1 hour)",
    )
    ADMIN_CHAT_API_KEY: str = Field(
        default="",
        description="X-API-Key for Port 8001 admin query endpoint",
    )

    # Public Ask Gateway (ai.hiva.chat/ask) — unauthenticated public endpoints
    PUBLIC_ASK_ENABLED: bool = Field(
        default=True,
        description="Master switch for the /api/public/ask/* gateway. "
                    "Set to false to return 503 on all public-ask routes.",
    )
    PUBLIC_ASK_REDIS_DB: int = Field(
        default=6,
        description="Redis DB index for public-gateway rate limiting + sessions. "
                    "Isolated from agent DB 3 so abuse cannot evict live sessions.",
    )
    PUBLIC_ASK_RATE_PER_MIN: int = Field(
        default=20,
        description="Max public-ask requests per IP per minute.",
    )
    PUBLIC_ASK_RATE_PER_DAY: int = Field(
        default=200,
        description="Max public-ask requests per IP per day.",
    )
    PUBLIC_ASK_SESSION_TTL_SECONDS: int = Field(
        default=1800,
        description="TTL for public-ask multi-turn session context (default 30 min).",
    )
    PUBLIC_ASK_MAX_TURNS: int = Field(
        default=20,
        description="Max turns retained per public-ask session (LIFO cap).",
    )

    # HIP Database (Read-Only) — Shared claims database for vetting service
    HIP_DB_HOST: str = Field(
        default="claimify-api.hayokmedicare.ng",
        description="HIP MySQL database host",
    )
    HIP_DB_PORT: int = Field(
        default=3306,
        description="HIP MySQL database port",
    )
    HIP_DB_NAME: str = Field(
        default="hip",
        description="HIP MySQL database name",
    )
    HIP_DB_USER: str = Field(
        default="hipnanle",
        description="HIP MySQL database user",
    )
    HIP_DB_PASSWORD: str = Field(
        default="",
        description="HIP MySQL database password",
    )

    @field_validator("PLATFORM_ADMIN_KEY", mode="after")
    @classmethod
    def check_platform_key(cls, v, info):
        if v == "changeme-platform-key":
            import os
            if os.getenv("ENVIRONMENT", "development") == "production":
                raise ValueError("PLATFORM_ADMIN_KEY must be changed in production")
        return v

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


settings = PlatformSettings()
