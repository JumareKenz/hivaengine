"""
Per-state Groq API key management with budget tracking.
Each of the 9 states gets its own Groq API key (from Vault) with independent
rate limits and monthly spend budgets.
"""
import time
import logging
import threading
from typing import Dict, Any, Optional, List
from dataclasses import dataclass, field

import aiohttp

from app.core.config import settings
from app.core.circuit_breaker import CircuitBreaker, CircuitBreakerOpen

logger = logging.getLogger("hiva.groq_state")


@dataclass
class StateGroqConfig:
    """Configuration for one state's LLM API access."""
    state_code: str
    api_key: str
    monthly_budget_usd: float = 100.0
    requests_per_minute: int = 100
    model: str = "openai/gpt-oss-120b"


@dataclass
class UsageRecord:
    """Tracks usage for budget enforcement."""
    total_requests: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    month_start: float = field(default_factory=time.time)
    last_request: float = 0.0
    minute_requests: int = 0
    minute_window_start: float = field(default_factory=time.time)

    def reset_if_new_month(self):
        """Reset counters at month boundary."""
        import datetime
        now = datetime.datetime.now(datetime.timezone.utc)
        start = datetime.datetime.fromtimestamp(self.month_start, datetime.timezone.utc)
        if now.month != start.month or now.year != start.year:
            self.total_requests = 0
            self.total_tokens = 0
            self.estimated_cost_usd = 0.0
            self.month_start = time.time()

    def check_rate_limit(self, rpm: int) -> bool:
        """Return True if under rate limit."""
        now = time.time()
        if now - self.minute_window_start >= 60:
            self.minute_requests = 0
            self.minute_window_start = now
        return self.minute_requests < rpm


# Cost estimation: ~$0.05 per 1M input tokens, ~$0.10 per 1M output tokens (Llama models on Groq)
COST_PER_1K_TOKENS = 0.0001


class StateGroqClient:
    """Groq client bound to a single state with budget enforcement."""

    FALLBACK_MODELS = [
        "openai/gpt-oss-120b",
    ]

    def __init__(self, config: StateGroqConfig):
        self.config = config
        self.usage = UsageRecord()
        self.circuit = CircuitBreaker(
            name=f"groq_{config.state_code}",
            failure_threshold=5,
            recovery_timeout=30.0,
            half_open_max_calls=1,
        )
        self._lock = threading.Lock()

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.1,
        max_tokens: int = 2000,
    ) -> str:
        """Generate completion with budget check and usage tracking."""
        # Budget check
        budget_ok = await self._check_budget()
        if not budget_ok:
            raise RuntimeError(
                f"Monthly budget exceeded for state '{self.config.state_code}': "
                f"${self.usage.estimated_cost_usd:.2f} / ${self.config.monthly_budget_usd:.2f}"
            )

        # Rate limit check
        with self._lock:
            if not self.usage.check_rate_limit(self.config.requests_per_minute):
                raise RuntimeError(
                    f"Rate limit exceeded for state '{self.config.state_code}': "
                    f"{self.config.requests_per_minute} RPM"
                )
            self.usage.minute_requests += 1

        messages: list = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        return await self.circuit.call(
            self._call_with_fallback, messages, temperature, max_tokens
        )

    async def _call_with_fallback(
        self,
        messages: list,
        temperature: float,
        max_tokens: int,
    ) -> str:
        """Try models in order with fallback."""
        models = [self.config.model] + [
            m for m in self.FALLBACK_MODELS if m != self.config.model
        ]
        last_error = None
        for model in models:
            try:
                result, tokens_used = await self._call_api(messages, model, temperature, max_tokens)
                # Track usage
                with self._lock:
                    self.usage.total_requests += 1
                    self.usage.total_tokens += tokens_used
                    self.usage.estimated_cost_usd += (tokens_used / 1000) * COST_PER_1K_TOKENS
                    self.usage.last_request = time.time()
                return result
            except Exception as e:
                last_error = e
                logger.warning("State %s model %s failed: %s", self.config.state_code, model, e)
                continue
        raise RuntimeError(f"All Groq models failed for state '{self.config.state_code}': {last_error}")

    async def _call_api(
        self,
        messages: list,
        model: str,
        temperature: float,
        max_tokens: int,
    ) -> tuple:
        """Single Groq API call. Returns (content, tokens_used)."""
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        base_url = settings.OPENROUTER_BASE_URL
        timeout = aiohttp.ClientTimeout(total=settings.LLM_TIMEOUT)

        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                f"{base_url}/chat/completions",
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
                content = data["choices"][0]["message"]["content"]
                usage = data.get("usage", {})
                tokens = usage.get("total_tokens", 0)
                return content, tokens

    async def _check_budget(self) -> bool:
        """Enforce monthly spend limit."""
        with self._lock:
            self.usage.reset_if_new_month()
            return self.usage.estimated_cost_usd < self.config.monthly_budget_usd

    def get_usage(self) -> Dict[str, Any]:
        """Return current usage stats."""
        with self._lock:
            self.usage.reset_if_new_month()
            return {
                "state_code": self.config.state_code,
                "total_requests": self.usage.total_requests,
                "total_tokens": self.usage.total_tokens,
                "estimated_cost_usd": round(self.usage.estimated_cost_usd, 4),
                "monthly_budget_usd": self.config.monthly_budget_usd,
                "budget_remaining_usd": round(
                    self.config.monthly_budget_usd - self.usage.estimated_cost_usd, 4
                ),
                "rpm_limit": self.config.requests_per_minute,
            }


class StateGroqManager:
    """
    Manages 9 per-state Groq clients with independent API keys from Vault.

    Failure modes handled:
    - Vault unavailable for a state key: fall back to shared GROQ_API_KEY
    - Per-state budget exceeded: raise, caller handles degradation
    - All models fail for a state: raise, caller handles degradation
    """

    def __init__(self):
        self._clients: Dict[str, StateGroqClient] = {}
        self._initialized = False

    def initialize(self, state_configs: Optional[Dict[str, Dict[str, Any]]] = None):
        """
        Initialize per-state Groq clients.
        Tries Vault for per-state keys, falls back to shared key.
        """
        from app.core.state_config import state_config_manager

        vault_client = None
        try:
            from app.core.vault_client import get_vault_client
            vault_client = get_vault_client()
        except Exception:
            pass

        shared_key = settings.OPENROUTER_API_KEY or settings.GROQ_API_KEY
        state_codes = state_config_manager.list_codes()

        for code in state_codes:
            # Try Vault per-state key
            api_key = None
            if vault_client:
                try:
                    api_key = vault_client.get_groq_key(code)
                except Exception as e:
                    logger.warning("Vault key for state '%s' unavailable: %s", code, e)

            # Fallback to shared key
            if not api_key:
                api_key = shared_key

            if not api_key:
                logger.error("No Groq API key for state '%s' — skipping", code)
                continue

            # Load per-state config overrides
            budget = 100.0
            rpm = 100
            model = settings.GROQ_PRIMARY_MODEL or "openai/gpt-oss-120b"
            if state_configs and code in state_configs:
                cfg = state_configs[code]
                budget = cfg.get("budget", budget)
                rpm = cfg.get("rpm", rpm)
                model = cfg.get("model", model)

            config = StateGroqConfig(
                state_code=code,
                api_key=api_key,
                monthly_budget_usd=budget,
                requests_per_minute=rpm,
                model=model,
            )
            self._clients[code] = StateGroqClient(config)

        self._initialized = True
        logger.info(
            "StateGroqManager initialized: %d state clients (%s)",
            len(self._clients),
            ", ".join(self._clients.keys()),
        )

    def get_client(self, state_code: str) -> StateGroqClient:
        """Return client for a specific state."""
        code = state_code.lower()
        client = self._clients.get(code)
        if not client:
            raise KeyError(f"No Groq client for state '{state_code}'")
        return client

    async def get_usage_report(self) -> Dict[str, Any]:
        """Per-state spend, budget, and request counts."""
        report = {}
        for code, client in self._clients.items():
            report[code] = client.get_usage()
        return report

    @property
    def is_initialized(self) -> bool:
        return self._initialized

    @property
    def state_count(self) -> int:
        return len(self._clients)


# Module-level singleton
_state_groq_manager: Optional[StateGroqManager] = None


def get_state_groq_manager() -> Optional[StateGroqManager]:
    return _state_groq_manager


def initialize_state_groq(state_configs: Optional[Dict[str, Dict[str, Any]]] = None) -> StateGroqManager:
    global _state_groq_manager
    _state_groq_manager = StateGroqManager()
    _state_groq_manager.initialize(state_configs)
    return _state_groq_manager
