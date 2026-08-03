"""
Groq LLM client for v2 state-isolated queries.
Same interface, Groq backend.
Supports system prompts for state-aware SQL generation.
Includes circuit breaker for resilience.
"""
import aiohttp
import logging
from typing import Optional, List, Dict, Any
from app.core.config import settings
from app.core.circuit_breaker import CircuitBreaker, CircuitBreakerOpen

logger = logging.getLogger("hiva.llm")


class OpenRouterClient:
    """Groq LLM client with model fallback chain and circuit breaker."""

    MODELS = [
        "openai/gpt-oss-120b",
    ]

    def __init__(self):
        self.api_key = settings.OPENROUTER_API_KEY or settings.GROQ_API_KEY
        self.base_url = settings.OPENROUTER_BASE_URL
        self.timeout = settings.LLM_TIMEOUT
        self._current_model_idx = 0
        self.circuit = CircuitBreaker(
            name="groq_api",
            failure_threshold=5,
            recovery_timeout=30.0,
            half_open_max_calls=1,
        )

    @property
    def model(self) -> str:
        model_override = getattr(settings, "GROQ_PRIMARY_MODEL", None)
        if model_override:
            return model_override
        return self.MODELS[self._current_model_idx]

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.1,
        max_tokens: int = 2000,
    ) -> str:
        """Generate a completion using Groq API with circuit breaker protection."""
        if not self.api_key:
            raise RuntimeError("OPENROUTER_API_KEY not configured")

        if settings.USE_SHARED_LLM_CLIENT:
            return await self._generate_via_shared_client(prompt, system_prompt, temperature, max_tokens)

        messages: List[Dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        return await self.circuit.call(
            self._generate_with_fallback,
            messages,
            temperature,
            max_tokens,
        )

    async def _generate_via_shared_client(
        self,
        prompt: str,
        system_prompt: Optional[str],
        temperature: float,
        max_tokens: int,
    ) -> str:
        """
        USE_SHARED_LLM_CLIENT=True path: delegate to shared.llm.SharedLLMClient
        instead of this file's private aiohttp + CircuitBreaker implementation.

        Imported lazily so the default (flag off) code path never requires
        shared.llm's dependencies (tenacity) to be installed.
        """
        from shared.llm import ProviderSpec, SharedLLMClient

        if not hasattr(self, "_shared_client"):
            self._shared_client = SharedLLMClient(
                providers=[
                    ProviderSpec(
                        name="groq",
                        kind="openai_compatible",
                        api_key=self.api_key,
                        base_url=self.base_url,
                        model=self.model,
                    )
                ],
                timeout=float(self.timeout),
            )

        try:
            result = await self._shared_client.generate(
                prompt, system_prompt=system_prompt, temperature=temperature, max_tokens=max_tokens
            )
            try:
                from app.core.metrics import metrics
                metrics.groq_calls.labels(model=self.model, status="success").inc()
            except Exception:
                pass
            return result
        except Exception as e:
            try:
                from app.core.metrics import metrics
                metrics.groq_calls.labels(model=self.model, status="error").inc()
            except Exception:
                pass
            # Preserve this file's existing error contract (RuntimeError), so
            # callers written against the legacy path don't need to change
            # their except clauses to switch the flag on.
            raise RuntimeError(str(e)) from e

    async def _generate_with_fallback(
        self,
        messages: List[Dict[str, str]],
        temperature: float,
        max_tokens: int,
    ) -> str:
        """Try models in order with fallback."""
        last_error = None
        for attempt in range(len(self.MODELS)):
            model = self.MODELS[(self._current_model_idx + attempt) % len(self.MODELS)]
            try:
                result = await self._call_api(messages, model, temperature, max_tokens)
                self._current_model_idx = (self._current_model_idx + attempt) % len(self.MODELS)

                try:
                    from app.core.metrics import metrics
                    metrics.groq_calls.labels(model=model, status="success").inc()
                except Exception:
                    pass

                return result
            except Exception as e:
                last_error = e
                logger.warning(f"Groq model {model} failed: {e}")

                try:
                    from app.core.metrics import metrics
                    metrics.groq_calls.labels(model=model, status="error").inc()
                except Exception:
                    pass

                continue

        raise RuntimeError(f"All Groq models failed. Last error: {last_error}")

    async def _call_api(
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float,
        max_tokens: int,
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
        }

        timeout = aiohttp.ClientTimeout(total=self.timeout)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                f"{self.base_url}/chat/completions",
                headers=headers,
                json=payload,
            ) as resp:
                if resp.status == 429:
                    body = await resp.text()
                    raise RuntimeError(f"Groq rate limited (429): {body}")
                if resp.status != 200:
                    body = await resp.text()
                    raise RuntimeError(f"Groq API error {resp.status}: {body}")
                data = await resp.json()
                return data["choices"][0]["message"]["content"]


# Backward-compatible alias
GroqClient = OpenRouterClient

# Global instance
groq_client = OpenRouterClient()
