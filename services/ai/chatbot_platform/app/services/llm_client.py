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


async def call_llm(
    messages: List[Dict],
    temperature: float = 0.1,
    max_tokens: int = 1024,
) -> str:
    """
    Call LLM with Groq → RunPod failover chain.
    Returns the generated text.
    """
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
