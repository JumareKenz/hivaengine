"""
Tests for Milestone 4's shadow-mode NLI grounding measurement
(app/safety/grounding_firewall.py). These mock the NLI model and call_llm —
the real model is too slow/heavy for the unit suite; test_nli_grounding.py
already covers the real model in a separate, slower script-style suite.

Covers: _get_nli_model's new SHADOW_NLI_GROUNDING gate, the reformat-retry
logic in _check_grounding_nli_with_retry, _reformat_premise_via_llm's
never-raises contract, and shadow_check_nli_grounding's never-raises
contract + logging. rag_engine.py's fire-and-forget call-site wiring is
covered separately in tests/unit/test_rag_engine_shadow_nli.py.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from app.safety import grounding_firewall as gf


@pytest.fixture(autouse=True)
def _reset_nli_globals():
    """Each test gets a clean slate for the module-level lazy-loaded model."""
    gf._nli_model = None
    gf._nli_available = False
    yield
    gf._nli_model = None
    gf._nli_available = False


def _fake_predict(logits_per_pair):
    """Build a fake CrossEncoder.predict() returning the given logit rows."""
    return MagicMock(return_value=np.array(logits_per_pair))


LOW_LOGITS = [3.0, -3.0, 0.0]  # entailment (index 1) ~0.002
HIGH_LOGITS = [-3.0, 3.0, -3.0]  # entailment (index 1) ~0.986


def test_get_nli_model_loads_when_shadow_enabled_even_if_disabled(monkeypatch):
    monkeypatch.setattr(gf.settings, "ENABLE_NLI_GROUNDING", False)
    monkeypatch.setattr(gf.settings, "SHADOW_NLI_GROUNDING", True)

    fake_model = MagicMock()
    with patch("sentence_transformers.CrossEncoder", return_value=fake_model) as mock_ce:
        model = gf._get_nli_model()

    mock_ce.assert_called_once()
    assert model is fake_model


def test_get_nli_model_does_not_load_when_both_flags_off(monkeypatch):
    monkeypatch.setattr(gf.settings, "ENABLE_NLI_GROUNDING", False)
    monkeypatch.setattr(gf.settings, "SHADOW_NLI_GROUNDING", False)

    with patch("sentence_transformers.CrossEncoder") as mock_ce:
        model = gf._get_nli_model()

    mock_ce.assert_not_called()
    assert model is None


@pytest.mark.asyncio
async def test_retry_skipped_when_raw_premise_already_passes(monkeypatch):
    fake_model = MagicMock()
    fake_model.predict = _fake_predict([HIGH_LOGITS])
    monkeypatch.setattr(gf, "_get_nli_model", lambda: fake_model)

    with patch("app.safety.grounding_firewall._reformat_premise_via_llm", new=AsyncMock()) as mock_reformat:
        is_grounded, score, reason = await gf._check_grounding_nli_with_retry("answer", ["premise"])

    assert is_grounded is True
    assert "reformat" not in reason
    mock_reformat.assert_not_called()


@pytest.mark.asyncio
async def test_retry_succeeds_when_reformatted_premise_clears_threshold(monkeypatch):
    fake_model = MagicMock()
    # First call (raw premise): low score. Second call (reformatted premise): high score.
    fake_model.predict = MagicMock(side_effect=[np.array([LOW_LOGITS]), np.array([HIGH_LOGITS])])
    monkeypatch.setattr(gf, "_get_nli_model", lambda: fake_model)

    with patch(
        "app.safety.grounding_firewall._reformat_premise_via_llm",
        new=AsyncMock(return_value="A full sentence version of the premise."),
    ):
        is_grounded, score, reason = await gf._check_grounding_nli_with_retry("answer", ["Age 0-5: Amox 250mg"])

    assert is_grounded is True
    assert "entailed after premise reformatting" in reason
    assert fake_model.predict.call_count == 2


@pytest.mark.asyncio
async def test_retry_stays_refused_when_reformat_does_not_help(monkeypatch):
    fake_model = MagicMock()
    fake_model.predict = MagicMock(side_effect=[np.array([LOW_LOGITS]), np.array([LOW_LOGITS])])
    monkeypatch.setattr(gf, "_get_nli_model", lambda: fake_model)

    with patch(
        "app.safety.grounding_firewall._reformat_premise_via_llm",
        new=AsyncMock(return_value="Still doesn't support the answer."),
    ):
        is_grounded, score, reason = await gf._check_grounding_nli_with_retry("answer", ["premise"])

    assert is_grounded is False
    assert "reformat retry did not help" in reason


@pytest.mark.asyncio
async def test_retry_not_attempted_when_reformat_call_fails(monkeypatch):
    fake_model = MagicMock()
    fake_model.predict = _fake_predict([LOW_LOGITS])
    monkeypatch.setattr(gf, "_get_nli_model", lambda: fake_model)

    with patch(
        "app.safety.grounding_firewall._reformat_premise_via_llm",
        new=AsyncMock(return_value=None),  # simulates a failed reformat call
    ):
        is_grounded, score, reason = await gf._check_grounding_nli_with_retry("answer", ["premise"])

    assert is_grounded is False
    assert fake_model.predict.call_count == 1  # no second (retry) predict call


@pytest.mark.asyncio
async def test_reformat_premise_returns_none_on_call_llm_failure():
    with patch("app.services.llm_client.call_llm", new=AsyncMock(side_effect=RuntimeError("groq down"))):
        result = await gf._reformat_premise_via_llm("Age 0-5: Amox 250mg")

    assert result is None


@pytest.mark.asyncio
async def test_reformat_premise_returns_text_on_success():
    with patch("app.services.llm_client.call_llm", new=AsyncMock(return_value="A full sentence.")):
        result = await gf._reformat_premise_via_llm("Age 0-5: Amox 250mg")

    assert result == "A full sentence."


@pytest.mark.asyncio
async def test_shadow_check_never_raises_when_nli_unavailable(monkeypatch):
    monkeypatch.setattr(gf, "_get_nli_model", lambda: None)

    # Should not raise, even though _check_grounding_nli_with_retry will
    # raise RuntimeError internally (model unavailable).
    await gf.shadow_check_nli_grounding(
        "answer", ["premise"], actual_result=(True, 0.8, "term overlap passed"), chatbot_id="test-bot"
    )


@pytest.mark.asyncio
async def test_shadow_check_logs_comparison_on_success(monkeypatch, caplog):
    fake_model = MagicMock()
    fake_model.predict = _fake_predict([HIGH_LOGITS])
    monkeypatch.setattr(gf, "_get_nli_model", lambda: fake_model)

    import logging

    with caplog.at_level(logging.INFO, logger="app.safety.grounding_firewall"):
        await gf.shadow_check_nli_grounding(
            "answer", ["premise"], actual_result=(False, 0.2, "term overlap failed"), chatbot_id="test-bot"
        )

    records = [r for r in caplog.records if getattr(r, "event", None) == "shadow_nli_grounding"]
    assert len(records) == 1
    assert records[0].chatbot_id == "test-bot"
    assert records[0].actual_grounded is False
    assert records[0].shadow_grounded is True
    assert records[0].agree is False
