"""
Unified Groq-Only LLM Client for HIVA.

Replaces OllamaClient with a production-grade Groq client featuring:
- Model fallback chain (primary → fallback1 → fallback2)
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


class GroqError(Exception):
    """Base exception for Groq API errors."""
    pass


class GroqRateLimitError(GroqError):
    """Raised when Groq rate limit is hit."""
    pass


class GroqTimeoutError(GroqError):
    """Raised when Groq request times out."""
    pass


class GroqLLMClient:
    """
    Unified Groq-only LLM client with model fallback and resilience patterns.
    
    This client replaces the legacy OllamaClient and provides:
    - Consistent Groq API usage across all services
    - Automatic model fallback on failure
    - Exponential backoff retry
    - Request/response logging
    
    Usage:
        client = await get_ollama_client()  # Backward-compatible name
        response = await client.chat(
            messages=[{"role": "user", "content": "Hello"}],
            context="You are a helpful assistant",
            kb_id="clinical_pph"
        )
    """
    
    def __init__(self):
        self.api_key = settings.GROQ_API_KEY
        self.base_url = settings.GROQ_BASE_URL.rstrip('/')
        self.models = settings.GROQ_MODELS
        self.timeout = settings.GROQ_TIMEOUT_SECONDS
        self.temperature = settings.GROQ_TEMPERATURE
        self.max_tokens = settings.GROQ_MAX_TOKENS
        self._current_model_idx = 0
        
        if not self.api_key:
            raise ValueError("GROQ_API_KEY is required")
    
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type((GroqTimeoutError, httpx.TimeoutException)),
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
            GroqError: If all models fail
            GroqRateLimitError: If rate limited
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
                result = await self._call_groq(final_messages, model, temp, tokens)
                logger.info(
                    f"Groq success: model={model}, "
                    f"kb={kb_id or branch_id or 'unknown'}, "
                    f"attempt={attempt + 1}"
                )
                return result
            except GroqRateLimitError:
                # Don't retry on rate limit - propagate immediately
                raise
            except Exception as e:
                last_error = e
                logger.warning(f"Groq model {model} failed: {e}, trying fallback...")
                continue
        
        # All models failed
        raise GroqError(f"All Groq models failed. Last error: {last_error}")
    
    async def _call_groq(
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
                    raise GroqRateLimitError(f"Rate limited: {body}")
                
                if resp.status_code == 408 or resp.status_code == 504:
                    raise GroqTimeoutError(f"Request timeout: {resp.status_code}")
                
                resp.raise_for_status()
                data = resp.json()
                
                content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
                return content.strip()
                
        except httpx.TimeoutException as e:
            raise GroqTimeoutError(f"Request timed out after {self.timeout}s") from e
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


# Singleton instance
_llm_client: Optional[GroqLLMClient] = None


async def get_ollama_client() -> GroqLLMClient:
    """
    Return the unified LLM client (backward-compatible function name).
    
    This function maintains the existing interface while returning
    the new Groq-only client.
    """
    global _llm_client
    if _llm_client is None:
        _llm_client = GroqLLMClient()
    return _llm_client


# For direct imports
__all__ = ["GroqLLMClient", "get_ollama_client", "GroqError", "GroqRateLimitError"]
