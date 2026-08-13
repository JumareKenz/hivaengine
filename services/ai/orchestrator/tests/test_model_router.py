"""
ModelRouter._client_for() — TaskType.EXTRACTION must route to the fast client (settings.llm.
openrouter_model_fast), every other TaskType keeps using the default (heavy) client. This is the
seam app/tools/connectors/{fhir,rest_api}.py's plan_raw/plan_mutation calls and
app/graph/nodes/observe.py's replan decision now depend on.
"""

from app.core import bootstrap  # noqa: F401 — must import before any `shared.*` import, see its docstring

import shared.llm.client as llm_client_module
from shared.config import settings

from app.providers.model_router import ModelRouter
from app.providers.task_types import TaskType


def _reset_llm_singletons(monkeypatch):
    """get_shared_llm_client()/get_shared_fast_llm_client() memoize a process-wide singleton on
    first call — without resetting these, ModelRouter() in one test would silently reuse whatever
    client an earlier test (or app startup) already built, making these tests order-dependent on
    real global state instead of on this test's own monkeypatched settings."""
    monkeypatch.setattr(llm_client_module, "_shared_llm_client", None)
    monkeypatch.setattr(llm_client_module, "_shared_fast_llm_client", None)


def test_extraction_routes_to_the_fast_client(monkeypatch):
    _reset_llm_singletons(monkeypatch)
    monkeypatch.setattr(settings.llm, "openrouter_api_key", "k")
    monkeypatch.setattr(settings.llm, "openrouter_model", "openai/gpt-oss-120b")
    monkeypatch.setattr(settings.llm, "openrouter_model_fast", "openai/gpt-oss-20b")

    router = ModelRouter()

    assert router._client_for(TaskType.EXTRACTION) is router._fast_client
    assert router._client_for(TaskType.EXTRACTION) is not router._default_client


def test_reasoning_and_every_other_task_type_keeps_the_default_client(monkeypatch):
    _reset_llm_singletons(monkeypatch)
    monkeypatch.setattr(settings.llm, "openrouter_api_key", "k")
    monkeypatch.setattr(settings.llm, "openrouter_model", "openai/gpt-oss-120b")
    monkeypatch.setattr(settings.llm, "openrouter_model_fast", "openai/gpt-oss-20b")

    router = ModelRouter()

    for task in TaskType:
        if task == TaskType.EXTRACTION:
            continue
        assert router._client_for(task) is router._default_client


def test_extraction_falls_back_to_the_default_client_when_no_fast_model_configured(monkeypatch):
    """Safe default: an unconfigured fast model must not make EXTRACTION calls fail or silently
    use a different provider chain shape — see default_fast_providers()'s own fallback."""
    _reset_llm_singletons(monkeypatch)
    monkeypatch.setattr(settings.llm, "openrouter_api_key", "k")
    monkeypatch.setattr(settings.llm, "openrouter_model", "openai/gpt-oss-120b")
    monkeypatch.setattr(settings.llm, "openrouter_model_fast", None)

    router = ModelRouter()

    assert router._fast_client.providers == router._default_client.providers
