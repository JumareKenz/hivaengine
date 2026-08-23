"""Settings for the LibreChat OpenAI-compatible adapter.

This service translates LibreChat's OpenAI chat-completions protocol into calls against
HIVA's real per-product REST APIs, forwarding the caller's own HIVA API key so existing
scoped-key auth and HIU metering on the target service keep working unchanged — this adapter
never authenticates on its own behalf and never sees a org's full permission set beyond what
the forwarded key already grants.
"""

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    ADMIN_CHAT_BASE_URL: str = "http://admin_chat:8001"
    CHATBOT_PLATFORM_BASE_URL: str = "http://chatbot_platform:8400"
    REQUEST_TIMEOUT_SECONDS: float = 60.0

    # "Hiva Ask" concierge — reuses the same Groq configuration admin_chat already runs its
    # own LLM calls through (OPENROUTER_API_KEY/_BASE_URL/_MODEL in its .env — the var names
    # predate a provider switch to Groq's own OpenAI-compatible endpoint, kept for continuity).
    GROQ_API_KEY: str = ""
    GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"
    GROQ_MODEL: str = "openai/gpt-oss-120b"

    # Self-service "Connect your HIVA product" flow (app/setup/) — the only code in this
    # service that holds these two admin-level secrets, and only ever uses them after a
    # verified email (see app/setup/otp.py). Must match the real values in admin_chat's and
    # chatbot_platform's own .env files.
    PLATFORM_MASTER_KEY: str = ""
    PLATFORM_ADMIN_KEY: str = ""
    INTERNAL_BRIDGE_SECRET: str = ""
    SETUP_TOKEN_SECRET: str = ""
    SETUP_STARTER_HIU: int = 50

    # Resend — same account/pattern as chatbot_platform's app/services/email_service.py,
    # just needs its own key here since this service has no email capability of its own yet.
    RESEND_API_KEY: str = ""
    RESEND_FROM_EMAIL: str = "hello@hiva.chat"

    class Config:
        env_file = ".env"


settings = Settings()
