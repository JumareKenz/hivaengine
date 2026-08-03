"""
Shared LLM client for HIVA services.

    from shared.llm import get_shared_llm_client

    client = get_shared_llm_client()
    answer = await client.generate("What is the claim status process?")

See client.py's module docstring for the resilience patterns this combines,
and /root/.claude/plans/splendid-conjuring-dream.md for what depends on this
and what's deliberately left untouched.
"""

from shared.llm.circuit_breaker import CircuitBreaker, CircuitBreakerOpen, CircuitState
from shared.llm.client import (
    LLMResponse,
    LLMUsage,
    ProviderSpec,
    SharedLLMClient,
    default_providers,
    get_shared_llm_client,
)
from shared.llm.errors import LLMError, LLMRateLimitError, LLMTimeoutError

__all__ = [
    "SharedLLMClient",
    "ProviderSpec",
    "LLMResponse",
    "LLMUsage",
    "default_providers",
    "get_shared_llm_client",
    "LLMError",
    "LLMRateLimitError",
    "LLMTimeoutError",
    "CircuitBreaker",
    "CircuitBreakerOpen",
    "CircuitState",
]
