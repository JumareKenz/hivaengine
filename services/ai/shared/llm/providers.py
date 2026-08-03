"""
Provider call functions for the shared LLM client.

Each function makes exactly one call to one provider and normalizes errors
onto the shared hierarchy in shared/llm/errors.py. shared/llm/client.py
wraps these with retry + circuit breaker + fallback-chain orchestration —
providers.py itself has no retry/fallback logic, so it stays trivially
testable in isolation.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import httpx

from shared.llm.errors import LLMError, LLMRateLimitError, LLMTimeoutError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProviderCallResult:
    """`usage` is only ever populated from a field the provider's own response actually
    contained — a missing/unrecognized shape leaves the whole dict `None` rather than
    fabricating partial numbers, matching this codebase's "descriptive only, never invented"
    convention for every other optional metric (StepEvidence.confidence, ...)."""

    content: str
    usage: Optional[Dict[str, Optional[int]]]  # {"prompt_tokens", "completion_tokens", "total_tokens"} or None


def _chat_completions_endpoint(base_url: str) -> str:
    """Build a /chat/completions URL, tolerating base URLs with or without a trailing /v1."""
    base = base_url.rstrip("/")
    return f"{base}/chat/completions" if base.endswith("/v1") else f"{base}/v1/chat/completions"


def _openai_usage(data: dict) -> Optional[Dict[str, Optional[int]]]:
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None
    return {
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "total_tokens": usage.get("total_tokens"),
    }


def _bedrock_usage(response: dict) -> Optional[Dict[str, Optional[int]]]:
    usage = response.get("usage")
    if not isinstance(usage, dict):
        return None
    return {
        "prompt_tokens": usage.get("inputTokens"),
        "completion_tokens": usage.get("outputTokens"),
        "total_tokens": usage.get("totalTokens"),
    }


async def call_openai_compatible(
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: List[Dict[str, str]],
    temperature: float,
    max_tokens: int,
    timeout: float,
) -> ProviderCallResult:
    """
    Call any OpenAI-compatible chat/completions endpoint (Groq, RunPod, ...).

    Raises:
        LLMRateLimitError: HTTP 429.
        LLMTimeoutError: HTTP 408/504, or the request itself timed out.
        LLMError: any other non-2xx response or transport failure.
    """
    endpoint = _chat_completions_endpoint(base_url)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(endpoint, headers=headers, json=payload)
    except httpx.TimeoutException as e:
        raise LLMTimeoutError(f"Request to {endpoint} timed out after {timeout}s") from e

    if resp.status_code == 429:
        raise LLMRateLimitError(f"Rate limited by {endpoint}: {resp.text[:500]}")
    if resp.status_code in (408, 504):
        raise LLMTimeoutError(f"Request timeout from {endpoint}: {resp.status_code}")
    if resp.status_code != 200:
        raise LLMError(f"{endpoint} returned {resp.status_code}: {resp.text[:500]}")

    data = resp.json()
    choices = data.get("choices", [])
    content = (choices[0].get("message", {}).get("content") or "").strip() if choices else ""
    return ProviderCallResult(content=content, usage=_openai_usage(data))


async def call_bedrock(
    *,
    model_id: str,
    region: str,
    messages: List[Dict[str, str]],
    temperature: float,
    max_tokens: int,
) -> ProviderCallResult:
    """
    Call an AWS Bedrock Converse-API model (e.g. Claude via Bedrock).

    boto3 is imported lazily so services that never configure a Bedrock
    provider are not forced to install it.

    Raises:
        LLMError: on any Bedrock client error or throttling response.
    """
    try:
        import boto3
        from botocore.exceptions import ClientError
    except ImportError as e:
        raise LLMError("boto3 is required to use the Bedrock provider but is not installed") from e

    system_messages = [m["content"] for m in messages if m.get("role") == "system"]
    turn_messages = [
        {"role": m["role"], "content": [{"text": m["content"]}]}
        for m in messages
        if m.get("role") in ("user", "assistant")
    ]

    def _invoke() -> ProviderCallResult:
        client = boto3.client("bedrock-runtime", region_name=region)
        kwargs: Dict[str, Any] = dict(
            modelId=model_id,
            messages=turn_messages,
            inferenceConfig={"temperature": temperature, "maxTokens": max_tokens},
        )
        if system_messages:
            kwargs["system"] = [{"text": "\n\n".join(system_messages)}]
        response = client.converse(**kwargs)
        content = response["output"]["message"]["content"][0]["text"].strip()
        return ProviderCallResult(content=content, usage=_bedrock_usage(response))

    try:
        import asyncio

        return await asyncio.to_thread(_invoke)
    except ClientError as e:
        error_code = e.response.get("Error", {}).get("Code", "")
        if error_code in ("ThrottlingException", "TooManyRequestsException"):
            raise LLMRateLimitError(f"Bedrock throttled: {e}") from e
        raise LLMError(f"Bedrock call failed: {e}") from e


__all__ = ["ProviderCallResult", "call_openai_compatible", "call_bedrock"]
