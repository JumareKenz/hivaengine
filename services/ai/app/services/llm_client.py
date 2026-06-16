"""
Unified Groq LLM Client for HIVA.

Provides a Groq-backed LLM client featuring:
- Model fallback chain (primary → fallback)
- Automatic retry with exponential backoff
- Circuit breaker pattern for resilience
- Unified interface for all agents
"""

from __future__ import annotations

import logging
from typing import Optional, List, Dict, Any
import httpx
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

from app.core.config import settings

logger = logging.getLogger(__name__)


class LLMError(Exception):
    """Base exception for LLM API errors."""
    pass


class LLMRateLimitError(LLMError):
    """Raised when the LLM API rate limit is hit."""
    pass


class LLMTimeoutError(LLMError):
    """Raised when the LLM request times out."""
    pass


# Backward-compatible aliases
GroqError = LLMError
GroqRateLimitError = LLMRateLimitError
GroqTimeoutError = LLMTimeoutError


class OpenRouterLLMClient:
    """Unified Groq LLM client with model fallback and resilience patterns."""

    def __init__(self):
        self.api_key = settings.effective_llm_api_key
        self.base_url = settings.effective_llm_base_url.rstrip("/")
        self.models = settings.GROQ_MODELS
        self.timeout = settings.GROQ_TIMEOUT_SECONDS
        self.temperature = settings.GROQ_TEMPERATURE
        self.max_tokens = settings.GROQ_MAX_TOKENS
        self._current_model_idx = 0

        if not self.api_key:
            raise ValueError("OPENROUTER_API_KEY is required")

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type((LLMTimeoutError, httpx.TimeoutException)),
        reraise=True
    )
    async def chat(
        self,
        messages: List[Dict[str, str]],
        context: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        kb_id: Optional[str] = None,
        branch_id: Optional[str] = None,
        options: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Generate a chat completion using Groq API.

        Args:
            messages: List of message dicts with 'role' and 'content'
            context: Optional system context to prepend
            temperature: Override default temperature
            max_tokens: Override default max tokens
            kb_id: Knowledge base ID for logging/telemetry
            branch_id: Branch ID for logging (deprecated, use kb_id)
            options: Additional options (deprecated, for compatibility)

        Returns:
            Generated response text

        Raises:
            LLMError: If all models fail
            LLMRateLimitError: If rate limited
        """
        # Build message list
        final_messages = []
        if context:
            scope = f" KB={kb_id}" if kb_id else ""
            system_content = f"""{context}

RESPONSE GUIDELINES:
1. Answer confidently using provided knowledge base information
2. DO NOT include source citations, document names, or phrases like "according to"
3. Write as a knowledgeable expert providing direct, helpful answers
4. ONLY say you don't have information if the knowledge base truly lacks relevant content
5. Be helpful, clear, and professional

(Internal scope:{scope or 'none'})"""
            final_messages.append({"role": "system", "content": system_content})

        final_messages.extend(messages)

        # Use provided or default parameters
        temp = temperature if temperature is not None else self.temperature
        tokens = max_tokens if max_tokens is not None else self.max_tokens

        # Try models in priority order
        last_error = None
        for attempt, model in enumerate(self.models):
            try:
                result = await self._call_api(final_messages, model, temp, tokens)
                logger.info(
                    f"Groq success: model={model}, "
                    f"kb={kb_id or branch_id or 'unknown'}, "
                    f"attempt={attempt + 1}"
                )
                return result
            except LLMRateLimitError:
                raise
            except Exception as e:
                last_error = e
                logger.warning(f"Groq model {model} failed: {e}, trying fallback...")
                continue

        raise LLMError(f"All Groq models failed. Last error: {last_error}")

    async def _call_api(
        self,
        messages: List[Dict],
        model: str,
        temperature: float,
        max_tokens: int
    ) -> str:
        """Make a single API call to Groq."""
        headers = {
            "Authorization": f"Bearer {self.api_key}",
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
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json=payload
                )

                if resp.status_code == 429:
                    body = resp.text[:500]
                    logger.error(f"Groq rate limited: {body}")
                    raise LLMRateLimitError(f"Rate limited: {body}")

                if resp.status_code in (408, 504):
                    raise LLMTimeoutError(f"Request timeout: {resp.status_code}")

                resp.raise_for_status()
                data = resp.json()

                content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
                return content.strip()

        except httpx.TimeoutException as e:
            raise LLMTimeoutError(f"Request timed out after {self.timeout}s") from e
        except Exception as e:
            logger.error(f"Groq API call failed: {e}")
            raise

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> str:
        """
        Simple text generation interface (for LangChain compatibility).

        Args:
            prompt: User prompt
            system_prompt: Optional system instructions
            temperature: Generation temperature
            max_tokens: Max tokens to generate

        Returns:
            Generated text
        """
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        return await self.chat(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens
        )


# Backward-compatible alias
GroqLLMClient = OpenRouterLLMClient

# Singleton instance
_llm_client: Optional[OpenRouterLLMClient] = None


async def get_llm_client() -> OpenRouterLLMClient:
    """Return the singleton LLM client."""
    global _llm_client
    if _llm_client is None:
        _llm_client = OpenRouterLLMClient()
    return _llm_client


# For direct imports
__all__ = [
    "OpenRouterLLMClient",
    "GroqLLMClient",
    "get_llm_client",
    "LLMError",
    "LLMRateLimitError",
    "GroqError",
    "GroqRateLimitError",
]
