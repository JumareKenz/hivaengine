"""
`diff_trace`/`aggregate_metrics` — the pure, DB/graph-free heart of
scripts/replay_and_evaluate.py's Evaluation Runner/Metrics stages. Loaded by file path since
scripts/ is a standalone tool directory, not an importable package (matches every other
scripts/e2e_verify_*.py's own convention of not being part of the app package).
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import importlib.util
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "replay_and_evaluate", Path(__file__).resolve().parents[1] / "scripts" / "replay_and_evaluate.py"
)
replay_and_evaluate = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(replay_and_evaluate)

diff_trace = replay_and_evaluate.diff_trace
aggregate_metrics = replay_and_evaluate.aggregate_metrics


def _baseline(**overrides) -> dict:
    base = {
        "goal": "find anomalies and report them", "replan_rounds": 0, "capabilities_invoked": 1,
        "total_tokens": 100, "total_latency_ms": 500, "success": True,
    }
    base.update(overrides)
    return base


def _replay(**overrides) -> dict:
    base = {"replan_rounds": 0, "capabilities_invoked": 1, "total_tokens": 100, "total_latency_ms": 500, "success": True}
    base.update(overrides)
    return base


class TestDiffTrace:
    def test_identical_traces_produce_zero_deltas(self):
        d = diff_trace(_baseline(), _replay())
        assert d["replan_rounds_delta"] == 0
        assert d["capabilities_invoked_delta"] == 0
        assert d["total_tokens_delta"] == 0
        assert d["total_latency_ms_delta"] == 0
        assert d["success_changed"] is False

    def test_regression_shows_positive_deltas_and_success_changed(self):
        d = diff_trace(
            _baseline(success=True),
            _replay(replan_rounds=2, capabilities_invoked=3, total_tokens=400, total_latency_ms=1500, success=False),
        )
        assert d["replan_rounds_delta"] == 2
        assert d["capabilities_invoked_delta"] == 2
        assert d["total_tokens_delta"] == 300
        assert d["total_latency_ms_delta"] == 1000
        assert d["success_changed"] is True
        assert d["baseline_success"] is True
        assert d["replay_success"] is False

    def test_improvement_shows_negative_deltas(self):
        d = diff_trace(
            _baseline(replan_rounds=2, capabilities_invoked=3, total_tokens=400, total_latency_ms=1500),
            _replay(replan_rounds=0, capabilities_invoked=1, total_tokens=100, total_latency_ms=500),
        )
        assert d["replan_rounds_delta"] == -2
        assert d["capabilities_invoked_delta"] == -2
        assert d["total_tokens_delta"] == -300
        assert d["total_latency_ms_delta"] == -1000

    def test_missing_total_latency_ms_treated_as_zero_not_a_crash(self):
        d = diff_trace(_baseline(total_latency_ms=None), _replay(total_latency_ms=None))
        assert d["total_latency_ms_delta"] == 0


class TestAggregateMetrics:
    def test_empty_diffs_reports_zero_count(self):
        assert aggregate_metrics([]) == {"count": 0}

    def test_all_unchanged_reports_full_completion_and_no_regressions(self):
        diffs = [diff_trace(_baseline(), _replay()) for _ in range(3)]
        metrics = aggregate_metrics(diffs)
        assert metrics["count"] == 3
        assert metrics["mean_replan_rounds_delta"] == 0
        assert metrics["baseline_completion_rate"] == 1.0
        assert metrics["replay_completion_rate"] == 1.0
        assert metrics["regressions"] == 0
        assert metrics["improvements"] == 0
        assert metrics["unchanged"] == 3

    def test_mixed_regressions_and_improvements_are_classified_correctly(self):
        diffs = [
            diff_trace(_baseline(success=True), _replay(success=False)),  # regression
            diff_trace(_baseline(success=False), _replay(success=True)),  # improvement
            diff_trace(_baseline(success=True), _replay(success=True)),  # unchanged
        ]
        metrics = aggregate_metrics(diffs)
        assert metrics["regressions"] == 1
        assert metrics["improvements"] == 1
        assert metrics["unchanged"] == 1
        assert metrics["baseline_completion_rate"] == pytest.approx(2 / 3)
        assert metrics["replay_completion_rate"] == pytest.approx(2 / 3)

    def test_mean_deltas_computed_correctly(self):
        diffs = [
            diff_trace(_baseline(total_tokens=100), _replay(total_tokens=200)),  # +100
            diff_trace(_baseline(total_tokens=100), _replay(total_tokens=100)),  # +0
        ]
        metrics = aggregate_metrics(diffs)
        assert metrics["mean_total_tokens_delta"] == 50
