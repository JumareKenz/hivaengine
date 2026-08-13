"""Numbers in a generated summary, checked against the findings they were written from.

The defect this exists for, observed live on 2026-08-13. Asked to explain the most important story
in the Epic Signal dataset, the summariser wrote:

    "Those entities average 14.5 appointments closed in 1-2 days, about 12 times higher than the
     average of 1.1 days for everyone else."

14.51 was that cohort's *Secure Chat Messages Received per Appointment*. "Appointments closed in
1-2 days" was the DEFINITION of the cohort, not a value. 1.10 was the comparison group's message
rate, not a number of days. Every digit in the sentence was real and the sentence was false, which
is why checking that numbers merely *exist* in the source is not enough — the check has to be on
the pairing of number to metric.
"""

import pytest

from app.core.grounded_narration import verify_narrated_numbers

FINDINGS = [
    "**Secure Chat Messages Received per Appointment** — cohort 14.51 vs rest 1.10 "
    "(**1224% higher**, n=30)",
    "**Appointments Closed - 1 to 2 Days** — cohort 0.061 vs rest 0.058 (5% higher, n=30)",
    "**Time in Notes per Day** — cohort 65.6 vs rest 31.5 (108% higher, n=30)",
]


class TestTheRealFailureIsCaught:
    def test_a_number_attached_to_the_wrong_metric_is_reported(self):
        answer = (
            "Those entities average 14.5 appointments closed in 1-2 days, about 12 times higher "
            "than the average of 1.1 days for everyone else."
        )
        rendered, problems = verify_narrated_numbers(answer, FINDINGS)
        assert any("14.5" in p and "not the metric" in p for p in problems)
        assert "could not be matched" in rendered
        assert rendered.startswith(answer), "never silently edited — the claim stays, disclosed"

    def test_an_invented_number_is_reported_separately(self):
        _, problems = verify_narrated_numbers("Efficiency rose by 47.3 points.", FINDINGS)
        assert any("47.3" in p and "does not appear" in p for p in problems)


class TestCorrectProseIsLeftAlone:
    """A verifier that cries wolf gets ignored, so the false-positive cases matter as much."""

    @pytest.mark.parametrize("answer", [
        "Secure Chat Messages Received per Appointment averaged 14.51 in the cohort versus 1.10.",
        "Appointments Closed - 1 to 2 Days sat at 0.061 against 0.058 for the rest.",
        "Time in Notes per Day was 65.6 in the cohort and 31.5 elsewhere.",
    ])
    def test_correctly_attributed_figures_pass(self, answer):
        rendered, problems = verify_narrated_numbers(answer, FINDINGS)
        assert problems == []
        assert rendered == answer

    def test_rounding_a_figure_for_prose_is_not_an_error(self):
        _, problems = verify_narrated_numbers(
            "Secure chat messages received per appointment ran near 14.5 against about 1.1.",
            FINDINGS,
        )
        assert problems == []

    def test_a_hyphenated_range_is_not_read_as_a_negative_number(self):
        """"closed in 1-2 days" yielded a phantom -2 before the number pattern was anchored."""
        from app.core.grounded_narration import numbers_in

        assert "-2" not in numbers_in("appointments closed in 1-2 days")

    def test_prose_with_no_numbers_is_untouched(self):
        rendered, problems = verify_narrated_numbers("Overall throughput looks healthy.", FINDINGS)
        assert problems == [] and rendered == "Overall throughput looks healthy."

    def test_no_findings_means_no_claims_to_check(self):
        assert verify_narrated_numbers("Anything at all, 999.", []) == ("Anything at all, 999.", [])


class TestLabelDetectionDoesNotInventMetrics:
    def test_a_bolded_quantity_is_not_treated_as_a_metric_name(self):
        """Findings bold their effect sizes ("**1224% higher**"). Read as a label, its only token
        is "higher", which matches almost any window — and the number beside it was then accepted
        as correctly attributed. The check passed by matching nothing in particular."""
        from app.core.grounded_narration import _metric_labels

        labels = _metric_labels(FINDINGS[0])
        assert "secure chat messages received per appointment" in labels
        assert not any("1224" in label for label in labels)

    def test_a_single_common_word_cannot_claim_a_window(self):
        from app.core.grounded_narration import _label_present

        assert not _label_present("higher", "everything here is higher than before")
        assert _label_present("time in notes per day", "the time in notes per day rose")


class TestTheSummaryUsesTheFindingsOwnWords:
    def test_top_findings_are_replaced_with_the_computed_narratives(self):
        """The model's rewrite of a finding can only lose the number-to-metric binding that the
        code-authored narrative already got right."""
        from app.fabric.insight import ExecutiveSummary, _grounded

        summary = ExecutiveSummary(
            overview="Things look fine.",
            top_findings=["Chat messages drive 14.5 appointments closed in 1-2 days"],
            risks=[], recommendations=[], expected_impact="",
        )
        grounded = _grounded(summary, [{"narrative": FINDINGS[0]}, {"narrative": FINDINGS[1]}])
        assert grounded.top_findings == [FINDINGS[0]]
        assert "14.5 appointments closed" not in " ".join(grounded.top_findings)

    def test_ungrounded_prose_is_disclosed_on_the_overview(self):
        from app.fabric.insight import ExecutiveSummary, _grounded

        summary = ExecutiveSummary(
            overview="Those entities average 14.5 appointments closed in 1-2 days.",
            top_findings=["x"], risks=[], recommendations=[], expected_impact="",
        )
        grounded = _grounded(summary, [{"narrative": f} for f in FINDINGS])
        assert "could not be matched" in grounded.overview

    def test_a_clean_summary_is_not_annotated(self):
        from app.fabric.insight import ExecutiveSummary, _grounded

        summary = ExecutiveSummary(
            overview="Secure Chat Messages Received per Appointment reached 14.51 in the cohort.",
            top_findings=["x"], risks=[], recommendations=[], expected_impact="",
        )
        grounded = _grounded(summary, [{"narrative": f} for f in FINDINGS])
        assert "⚠️" not in grounded.overview

    def test_no_findings_leaves_the_summary_untouched(self):
        from app.fabric.insight import ExecutiveSummary, _grounded

        summary = ExecutiveSummary(
            overview="o", top_findings=["a"], risks=[], recommendations=[], expected_impact="",
        )
        assert _grounded(summary, []) is summary
