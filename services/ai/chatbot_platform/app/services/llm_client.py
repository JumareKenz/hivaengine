"""
LLM client with Groq → RunPod failover chain.
"""

import logging
from typing import List, Dict, Optional

import httpx

from app.core.config import settings
from app.core.exceptions import LLMError

logger = logging.getLogger(__name__)

LLM_TIMEOUT = 60.0


async def _call_openai_compatible(
    endpoint: str,
    api_key: str,
    model: str,
    messages: List[Dict],
    temperature: float,
    max_tokens: int,
) -> str:
    """Call an OpenAI-compatible API (Groq, RunPod, etc.)."""
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }

    async with httpx.AsyncClient(timeout=LLM_TIMEOUT) as client:
        response = await client.post(endpoint, json=payload, headers=headers)
        if response.status_code != 200:
            raise LLMError(f"API returned {response.status_code}: {response.text[:300]}")
        data = response.json()

    choices = data.get("choices", [])
    if choices:
        return (choices[0].get("message", {}).get("content") or "").strip()
    return ""


_shared_llm_client = None


async def _call_llm_via_shared_client(
    messages: List[Dict],
    temperature: float,
    max_tokens: int,
) -> str:
    """
    USE_SHARED_LLM_CLIENT=True path: delegate to shared.llm.SharedLLMClient
    (same Groq -> RunPod chain, plus retry-on-timeout and a circuit breaker
    per provider) instead of this file's own implementation.

    Imported lazily so the default (flag off) code path never requires
    shared.llm's dependencies (tenacity) to be installed. Errors are
    re-raised as this module's own LLMError so existing callers' except
    clauses don't need to change.
    """
    global _shared_llm_client
    if _shared_llm_client is None:
        from shared.llm import ProviderSpec, SharedLLMClient

        providers = []
        openrouter_key = settings.OPENROUTER_API_KEY or settings.GROQ_API_KEY
        if openrouter_key:
            providers.append(
                ProviderSpec(
                    name="groq",
                    kind="openai_compatible",
                    api_key=openrouter_key,
                    base_url=settings.OPENROUTER_BASE_URL,
                    model=settings.OPENROUTER_MODEL or settings.GROQ_MODEL,
                )
            )
        if settings.RUNPOD_API_URL and settings.RUNPOD_API_KEY:
            providers.append(
                ProviderSpec(
                    name="runpod",
                    kind="openai_compatible",
                    api_key=settings.RUNPOD_API_KEY,
                    base_url=settings.RUNPOD_API_URL,
                    model=settings.RUNPOD_MODEL,
                )
            )
        _shared_llm_client = SharedLLMClient(providers=providers, timeout=LLM_TIMEOUT)

    from shared.llm.errors import LLMError as SharedLLMError

    try:
        return await _shared_llm_client.chat(messages, temperature=temperature, max_tokens=max_tokens)
    except SharedLLMError as e:
        raise LLMError(str(e)) from e


async def call_llm(
    messages: List[Dict],
    temperature: float = 0.1,
    max_tokens: int = 1024,
) -> str:
    """
    Call LLM with Groq → RunPod failover chain.
    Returns the generated text.
    """
    if settings.USE_SHARED_LLM_CLIENT:
        return await _call_llm_via_shared_client(messages, temperature, max_tokens)

    errors = []

    # 1. Try Groq
    openrouter_key = settings.OPENROUTER_API_KEY or settings.GROQ_API_KEY
    if openrouter_key:
        try:
            base = settings.OPENROUTER_BASE_URL.rstrip("/")
            endpoint = f"{base}/chat/completions" if base.endswith("/v1") else f"{base}/v1/chat/completions"
            model = settings.OPENROUTER_MODEL or settings.GROQ_MODEL
            return await _call_openai_compatible(
                endpoint, openrouter_key, model,
                messages, temperature, max_tokens,
            )
        except Exception as e:
            logger.warning("Groq failed, trying RunPod: %s", e)
            errors.append(f"Groq: {e}")

    # 2. Try RunPod
    if settings.RUNPOD_API_URL and settings.RUNPOD_API_KEY:
        try:
            base = settings.RUNPOD_API_URL.rstrip("/")
            endpoint = f"{base}/chat/completions" if base.endswith("/v1") else f"{base}/v1/chat/completions"
            return await _call_openai_compatible(
                endpoint, settings.RUNPOD_API_KEY, settings.RUNPOD_MODEL,
                messages, temperature, max_tokens,
            )
        except Exception as e:
            errors.append(f"RunPod: {e}")

    raise LLMError("All LLM providers failed: " + "; ".join(errors))
