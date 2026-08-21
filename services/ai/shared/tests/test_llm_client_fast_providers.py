"""
default_fast_providers() — the fallback chain used for TaskType.EXTRACTION-tier calls (see
app/providers/model_router.py in the orchestrator). Only the Groq entry's model should differ from
default_providers(); when no fast model is configured, the two chains must be identical (safe
behavior-preserving default).
"""

from shared.config import settings
from shared.llm.client import default_fast_providers, default_providers


def test_fast_providers_matches_default_when_no_fast_model_configured(monkeypatch):
    monkeypatch.setattr(settings.llm, "openrouter_api_key", "k")
    monkeypatch.setattr(settings.llm, "openrouter_model_fast", None)

    assert default_fast_providers() == default_providers()


def test_fast_providers_swaps_only_the_groq_entrys_model(monkeypatch):
    monkeypatch.setattr(settings.llm, "openrouter_api_key", "k")
    monkeypatch.setattr(settings.llm, "openrouter_model", "openai/gpt-oss-120b")
    monkeypatch.setattr(settings.llm, "openrouter_model_fast", "openai/gpt-oss-20b")
    monkeypatch.setattr(settings.llm, "runpod_api_key", "rk")
    monkeypatch.setattr(settings.llm, "runpod_base_url", "https://runpod.example")
    monkeypatch.setattr(settings.llm, "runpod_model", "some-runpod-model")

    default = default_providers()
    fast = default_fast_providers()

    assert len(default) == len(fast) == 2
    groq_default, groq_fast = default[0], fast[0]
    assert groq_default.name == groq_fast.name == "groq"
    assert groq_default.model == "openai/gpt-oss-120b"
    assert groq_fast.model == "openai/gpt-oss-20b"
    assert groq_default.api_key == groq_fast.api_key
    assert groq_default.base_url == groq_fast.base_url

    # RunPod is untouched — not configured with its own fast/heavy pair.
    assert default[1] == fast[1]
