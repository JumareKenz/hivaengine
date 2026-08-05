"""
AI provider abstraction (blueprint 03-agent-orchestration.md §3.4).

Deliberately thin: shared.llm.client.SharedLLMClient already does the hard part (provider
fallback chain, circuit breaker per provider, retry-with-backoff, Prometheus metrics) — see the
research findings that its own docstring says "additive only, nothing outside shared/ imports it
yet." This is that adoption. No orchestrator agent is allowed to instantiate its own LLM client;
every model call goes through ModelRouter.

Known gap, intentional for Phase A: shared.llm.client exposes only non-streaming generate()/
chat() (confirmed — no async-generator/streaming method exists there). Token-level streaming to
the frontend is therefore simulated at the API boundary (app/streaming/sse.py chunks the final
string) rather than hand-rolling a second, uncircuit-broken streaming path straight to a
provider. The correct fix is adding a real streaming method to shared/llm/client.py itself so
every service benefits — tracked as a follow-up, not worked around here.
"""

from app.core import bootstrap  # noqa: F401  (must import before `shared.*`)
from app.providers.task_types import TaskType  # noqa: F401 (re-exported for callers)
from shared.llm import LLMResponse, get_shared_fast_llm_client, get_shared_llm_client
from shared.llm.errors import LLMError


class ModelRouter:
    """Task-based selection layered on top of SharedLLMClient's availability-based fallback.

    TaskType.EXTRACTION routes to a lighter/faster sibling model (settings.llm.openrouter_model_fast,
    e.g. Groq's gpt-oss-20b alongside the default gpt-oss-120b) — for closed-set classification and
    structured param extraction calls (capability-agent replan decisions, REST/FHIR query-plan
    endpoint+param selection) that don't need the heavy reasoning model. Every other TaskType still
    resolves to the same default client — there is exactly one provider chain configured today for
    those (Groq/OpenRouter -> RunPod -> Bedrock), so there's nothing to differentiate yet. If
    openrouter_model_fast isn't set, the "fast" client is identical to the default one (see
    default_fast_providers()), so this degrades safely to the original Phase A behavior.
    """

    def __init__(self) -> None:
        self._default_client = get_shared_llm_client()
        self._fast_client = get_shared_fast_llm_client()

    def _client_for(self, task: TaskType):
        if task == TaskType.EXTRACTION:
            return self._fast_client
        return self._default_client

    async def generate(
        self,
        prompt: str,
        *,
        task: TaskType = TaskType.REASONING,
        system_prompt: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        client = self._client_for(task)
        try:
            return await client.generate(
                prompt,
                system_prompt=system_prompt,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        except LLMError:
            raise

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        task: TaskType = TaskType.REASONING,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        client = self._client_for(task)
        try:
            return await client.chat(
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        except LLMError:
            raise

    async def chat_with_usage(
        self,
        messages: list[dict[str, str]],
        *,
        task: TaskType = TaskType.REASONING,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Same call as chat(), plus real token/latency numbers — for callers building
        app/core/graph_state.py's `llm_calls` trace (see app/graph/nodes/trace.py)."""
        client = self._client_for(task)
        try:
            return await client.chat_with_usage(
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        except LLMError:
            raise


_model_router: ModelRouter | None = None


def get_model_router() -> ModelRouter:
    global _model_router
    if _model_router is None:
        _model_router = ModelRouter()
    return _model_router
