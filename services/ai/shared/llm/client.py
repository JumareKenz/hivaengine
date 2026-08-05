"""
Shared LLM client for HIVA services.

Every existing service (main_rag, chatbot_platform, admin_chat) wrote its
own LLM client, each with a different subset of the same three resilience
patterns. This client is the union of all three:

  - retry with exponential backoff on timeout, only within a single
    provider's attempts (main_rag's app/services/llm_client.py pattern)
  - a provider fallback chain — e.g. Groq -> RunPod -> Bedrock — so a
    failing/rate-limited provider doesn't take the whole call down
    (chatbot_platform's app/services/llm_client.py pattern)
  - a circuit breaker per provider so a degraded provider is skipped
    immediately instead of retried on every call
    (admin_chat's app/core/circuit_breaker.py, promoted to
    shared/llm/circuit_breaker.py)
  - optional Prometheus metrics, no-op if prometheus_client isn't
    installed in the calling service (admin_chat's groq_calls pattern)

This module is additive only — nothing outside shared/ imports it yet.
See /root/.claude/plans/splendid-conjuring-dream.md for the rollout plan
for migrating individual services onto it.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace
from typing import Dict, List, Optional

from tenacity import AsyncRetrying, stop_after_attempt, wait_exponential, retry_if_exception_type

from shared.llm.circuit_breaker import CircuitBreaker, CircuitBreakerOpen
from shared.llm.errors import LLMError, LLMRateLimitError, LLMTimeoutError
from shared.llm.providers import ProviderCallResult, call_bedrock, call_openai_compatible

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LLMUsage:
    """Only ever populated from a real provider response field — see
    ProviderCallResult's own docstring. Any field the provider didn't report stays `None`."""

    provider: str
    model: Optional[str]
    prompt_tokens: Optional[int]
    completion_tokens: Optional[int]
    total_tokens: Optional[int]
    latency_ms: int


@dataclass(frozen=True)
class LLMResponse:
    content: str
    usage: LLMUsage


@dataclass(frozen=True)
class ProviderSpec:
    """One entry in the fallback chain."""

    name: str
    kind: str  # "openai_compatible" | "bedrock"
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    model: Optional[str] = None
    region: Optional[str] = None


def default_providers() -> List[ProviderSpec]:
    """
    Build the provider chain from shared.config.settings.llm.

    Groq is included whenever an API key is configured. RunPod and Bedrock
    are included only when fully configured, so a service that never set
    them up simply gets a shorter (still valid) chain.
    """
    from shared.config import settings

    llm = settings.llm
    providers: List[ProviderSpec] = []

    groq_key = llm.openrouter_api_key or llm.groq_api_key
    if groq_key:
        providers.append(
            ProviderSpec(
                name="groq",
                kind="openai_compatible",
                api_key=groq_key,
                base_url=llm.openrouter_base_url or llm.groq_base_url,
                model=llm.openrouter_model or llm.groq_model,
            )
        )

    if llm.runpod_api_key and llm.runpod_base_url:
        providers.append(
            ProviderSpec(
                name="runpod",
                kind="openai_compatible",
                api_key=llm.runpod_api_key,
                base_url=llm.runpod_base_url,
                model=llm.runpod_model,
            )
        )

    if llm.bedrock_model_id:
        providers.append(
            ProviderSpec(
                name="bedrock",
                kind="bedrock",
                model=llm.bedrock_model_id,
                region=llm.bedrock_region,
            )
        )

    return providers


def default_fast_providers() -> List[ProviderSpec]:
    """Same fallback chain as default_providers(), but the Groq entry's model is swapped for its
    configured 'fast' sibling (llm.openrouter_model_fast) when one is set. RunPod/Bedrock entries
    are left unchanged — this codebase's only active provider today is Groq, and adding a fast
    variant for an unconfigured provider has nothing to differentiate. If openrouter_model_fast
    isn't set, this returns the exact same chain as default_providers() — the fast tier silently
    behaves identically to the default tier rather than erroring."""
    from shared.config import settings

    llm = settings.llm
    providers = default_providers()
    if not llm.openrouter_model_fast:
        return providers
    return [
        replace(p, model=llm.openrouter_model_fast) if p.name == "groq" else p
        for p in providers
    ]


def _record_metric(provider: str, status: str) -> None:
    """Best-effort Prometheus counter. No-op if prometheus_client isn't installed."""
    try:
        from prometheus_client import Counter

        if not hasattr(_record_metric, "_counter"):
            _record_metric._counter = Counter(
                "hiva_llm_calls_total",
                "LLM provider calls by provider and outcome",
                ["provider", "status"],
            )
        _record_metric._counter.labels(provider=provider, status=status).inc()
    except Exception:
        pass  # metrics are best-effort, never fail a call over them


class SharedLLMClient:
    """Unified LLM client with retry, per-provider circuit breaking, and fallback."""

    def __init__(
        self,
        providers: Optional[List[ProviderSpec]] = None,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        timeout: Optional[float] = None,
        retry_attempts: int = 3,
        retry_wait_min: float = 2,
        retry_wait_max: float = 10,
    ):
        self.providers = providers if providers is not None else default_providers()

        from shared.config import settings

        llm = settings.llm
        self.temperature = temperature if temperature is not None else llm.temperature
        self.max_tokens = max_tokens if max_tokens is not None else llm.max_tokens
        self.timeout = timeout if timeout is not None else float(llm.timeout)
        self.retry_attempts = retry_attempts
        self.retry_wait_min = retry_wait_min
        self.retry_wait_max = retry_wait_max

        self._breakers: Dict[str, CircuitBreaker] = {
            p.name: CircuitBreaker(name=p.name) for p in self.providers
        }

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> str:
        """Simple single-turn text generation."""
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        return await self.chat(messages, temperature=temperature, max_tokens=max_tokens)

    async def chat(
        self,
        messages: List[Dict[str, str]],
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> str:
        """Unchanged behavior/signature from before usage tracking existed — see chat_with_usage
        for the same call plus real token/latency numbers."""
        response = await self.chat_with_usage(messages, temperature=temperature, max_tokens=max_tokens)
        return response.content

    async def chat_with_usage(
        self,
        messages: List[Dict[str, str]],
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        """
        Run the fallback chain: try each configured provider in order,
        with retry-on-timeout and circuit breaking within each provider.

        Raises:
            LLMError: if every provider in the chain fails.
        """
        if not self.providers:
            raise LLMError("No LLM providers configured")

        temp = temperature if temperature is not None else self.temperature
        tokens = max_tokens if max_tokens is not None else self.max_tokens

        errors: List[str] = []
        for provider in self.providers:
            breaker = self._breakers[provider.name]
            started = time.monotonic()
            try:
                result = await breaker.call(self._call_with_retry, provider, messages, temp, tokens)
                _record_metric(provider.name, "success")
                latency_ms = int((time.monotonic() - started) * 1000)
                usage = result.usage or {}
                return LLMResponse(
                    content=result.content,
                    usage=LLMUsage(
                        provider=provider.name,
                        model=provider.model,
                        prompt_tokens=usage.get("prompt_tokens"),
                        completion_tokens=usage.get("completion_tokens"),
                        total_tokens=usage.get("total_tokens"),
                        latency_ms=latency_ms,
                    ),
                )
            except CircuitBreakerOpen as e:
                logger.warning(f"Provider '{provider.name}' circuit open, skipping: {e}")
                errors.append(f"{provider.name}: circuit open")
                _record_metric(provider.name, "circuit_open")
            except LLMRateLimitError as e:
                logger.warning(f"Provider '{provider.name}' rate limited: {e}")
                errors.append(f"{provider.name}: rate limited")
                _record_metric(provider.name, "rate_limited")
            except LLMError as e:
                logger.warning(f"Provider '{provider.name}' failed: {e}")
                errors.append(f"{provider.name}: {e}")
                _record_metric(provider.name, "error")

        raise LLMError("All LLM providers failed: " + "; ".join(errors))

    async def _call_with_retry(
        self,
        provider: ProviderSpec,
        messages: List[Dict[str, str]],
        temperature: float,
        max_tokens: int,
    ) -> ProviderCallResult:
        """Retry a single provider on timeout only — rate limits and other
        errors fall straight through to the next provider in the chain."""
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(self.retry_attempts),
            wait=wait_exponential(multiplier=1, min=self.retry_wait_min, max=self.retry_wait_max),
            retry=retry_if_exception_type(LLMTimeoutError),
            reraise=True,
        ):
            with attempt:
                return await self._call_provider(provider, messages, temperature, max_tokens)
        raise LLMError(f"Provider '{provider.name}' exhausted retries")  # pragma: no cover

    async def _call_provider(
        self,
        provider: ProviderSpec,
        messages: List[Dict[str, str]],
        temperature: float,
        max_tokens: int,
    ) -> ProviderCallResult:
        if provider.kind == "openai_compatible":
            return await call_openai_compatible(
                base_url=provider.base_url,
                api_key=provider.api_key,
                model=provider.model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=self.timeout,
            )
        if provider.kind == "bedrock":
            return await call_bedrock(
                model_id=provider.model,
                region=provider.region or "us-east-1",
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        raise LLMError(f"Unknown provider kind: {provider.kind}")


_shared_llm_client: Optional[SharedLLMClient] = None
_shared_fast_llm_client: Optional[SharedLLMClient] = None


def get_shared_llm_client() -> SharedLLMClient:
    """Return the process-wide singleton, built from shared.config.settings."""
    global _shared_llm_client
    if _shared_llm_client is None:
        _shared_llm_client = SharedLLMClient()
    return _shared_llm_client


def get_shared_fast_llm_client() -> SharedLLMClient:
    """Same resilience machinery as get_shared_llm_client() (retry/circuit-breaker/fallback), built
    from default_fast_providers() instead — see that function's docstring for the fallback shape."""
    global _shared_fast_llm_client
    if _shared_fast_llm_client is None:
        _shared_fast_llm_client = SharedLLMClient(providers=default_fast_providers())
    return _shared_fast_llm_client


__all__ = [
    "SharedLLMClient",
    "ProviderSpec",
    "LLMResponse",
    "LLMUsage",
    "default_providers",
    "default_fast_providers",
    "get_shared_llm_client",
    "get_shared_fast_llm_client",
]
