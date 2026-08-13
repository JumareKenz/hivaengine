"""
Two fixes aimed at the same defect class: an answer that is fluent, specific, and unfounded.

1. Metric value-kinds. A long-format `Value` column holds hundreds of incommensurable quantities
   and the dataset records no unit for any of them (`structured_dataset_columns.unit` is empty on
   every column, and is the wrong granularity regardless — the unit belongs to the metric). Asked
   about a metric running 0–192.61, answers said "192.61 hours"; the real unit is minutes per day.
   The model was filling a hole, not disobeying, so the fix supplies the missing fact in
   code-authored text rather than instructing the model not to guess.

2. Superlative refusal. "Which clinician is highest?" has one correct answer, and a 68-row sample
   of 1,147 clinicians cannot reach it. Every superlative that fell through to the sample path
   produced a confident wrong winner — "the Rheumatology physician who spends the most time writing
   notes — 118.9 minutes" against a real maximum of 179.72 in Family Medicine — each under an
   accurate sample caveat that did not stop the ranking being read as the answer.
"""

import pytest

from app.core.dataset_profile import (
    KIND_CONSTANT,
    KIND_COUNT,
    KIND_CONTINUOUS,
    KIND_PERCENTAGE,
    KIND_PROPORTION,
    MetricProfile,
    infer_metric_kind,
)
from app.tools.connectors.tabular import _asks_for_a_superlative


class TestMetricKindInference:
    """Shape is inferred from the numbers, so it holds in any domain. It never claims a unit."""

    def test_a_zero_to_one_metric_is_a_proportion(self):
        assert infer_metric_kind("Note Composition - Manual", 0.0, 1.0, False) == KIND_PROPORTION

    def test_whole_numbers_are_a_count(self):
        assert infer_metric_kind("Days with Appointments", 0.0, 28.0, True) == KIND_COUNT

    def test_an_unbounded_decimal_measure_admits_it_has_no_unit(self):
        kind = infer_metric_kind("Pajama Time", 0.0, 192.61, False)
        assert kind == KIND_CONTINUOUS
        assert "unit not recorded" in kind

    def test_a_single_valued_metric_is_constant(self):
        assert infer_metric_kind("Anything", 5.0, 5.0, True) == KIND_CONSTANT

    def test_percentage_needs_the_name_because_numbers_alone_cannot_tell(self):
        """0–100 is equally consistent with a count and a percentage; only the name separates them,
        and that is the single thing the name is consulted for."""
        assert infer_metric_kind("Percentage of Time in System", 0.0, 100.0, False) == KIND_PERCENTAGE
        assert infer_metric_kind("Messages per Day", 0.0, 100.0, False) == KIND_CONTINUOUS

    def test_the_caveat_names_no_unit_and_gives_the_real_range(self):
        caveat = MetricProfile("Pajama Time", 784, 0.0, 192.61, 4.55, KIND_CONTINUOUS).caveat()
        assert "records no unit" in caveat
        assert "0–192.6" in caveat
        for invented in ("hours", "minutes", "seconds"):
            assert invented not in caveat.lower()

    def test_a_proportion_says_plainly_that_it_has_no_unit(self):
        caveat = MetricProfile("Manual", 1125, 0.0, 1.0, 0.09, KIND_PROPORTION).caveat()
        assert "carries no unit" in caveat


class TestSuperlativeDetection:
    def test_ranking_questions_are_recognised(self):
        for question in (
            "Who are the 3 clinicians with the highest Pajama Time?",
            "Which specialty has the lowest documentation burden?",
            "Show me the top 5 departments",
            "Which clinician is the most interesting statistical outlier?",
            "What is the strongest signal in this data?",
            "Who is the worst performer?",
        ):
            assert _asks_for_a_superlative(question), question

    def test_descriptive_questions_are_not(self):
        for question in (
            "Describe what kind of information these rows contain.",
            "What metrics are available in this dataset?",
            "Explain the reporting period.",
            "Is documentation burden related to after-hours work?",
        ):
            assert not _asks_for_a_superlative(question), question


class TestRefusalText:
    def test_it_refuses_rather_than_hedges(self):
        from app.tools.connectors.tabular import _SUPERLATIVE_REFUSAL

        text = _SUPERLATIVE_REFUSAL.format(
            sample_size=f"{68:,}", total_rows=f"{151244:,}",
            coverage=" It covers 68 of 1,147 `Clinician Name` values.",
        )
        assert "can't answer that from a sample" in text
        # Thousands separators: a report a clinician reads should not print 151244.
        assert "151,244" in text and "151244" not in text
        # No raw column name in the prose — a reader says "clinician", not "EMP CID".
        assert "EMP CID" not in text
        # It must leave the user somewhere to go, not just decline.
        assert "instead" in text.lower()
        assert "one aggregate at a time" in text
