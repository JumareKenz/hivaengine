"""
LLM client with Groq → RunPod → Ollama failover chain.
Adapted from providers_rag/generator.py lines 194-274.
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


async def _call_ollama(
    api_url: str,
    model: str,
    messages: List[Dict],
    temperature: float,
) -> str:
    """Call Ollama API."""
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "options": {"temperature": temperature},
    }
    endpoint = f"{api_url.rstrip('/')}/api/chat"

    async with httpx.AsyncClient(timeout=LLM_TIMEOUT) as client:
        response = await client.post(endpoint, json=payload, headers={"Content-Type": "application/json"})
        if response.status_code != 200:
            raise LLMError(f"Ollama returned {response.status_code}: {response.text[:300]}")
        data = response.json()

    return (data.get("message", {}).get("content") or "").strip()


async def call_llm(
    messages: List[Dict],
    temperature: float = 0.1,
    max_tokens: int = 1024,
) -> str:
    """
    Call LLM with Groq → RunPod → Ollama failover chain.
    Returns the generated text.
    """
    errors = []

    # 1. Try Groq
    if settings.GROQ_API_KEY:
        try:
            base = settings.GROQ_API_URL.rstrip("/")
            endpoint = f"{base}/chat/completions" if base.endswith("/v1") else f"{base}/v1/chat/completions"
            return await _call_openai_compatible(
                endpoint, settings.GROQ_API_KEY, settings.GROQ_MODEL,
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
            logger.warning("RunPod failed, trying Ollama: %s", e)
            errors.append(f"RunPod: {e}")

    # 3. Try Ollama (local fallback)
    try:
        return await _call_ollama(
            settings.OLLAMA_API_URL, settings.OLLAMA_MODEL,
            messages, temperature,
        )
    except Exception as e:
        errors.append(f"Ollama: {e}")

    raise LLMError("All LLM providers failed: " + "; ".join(errors))
