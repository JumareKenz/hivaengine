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

    class Config:
        env_file = ".env"


settings = Settings()
