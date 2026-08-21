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

    class Config:
        env_file = ".env"


settings = Settings()
