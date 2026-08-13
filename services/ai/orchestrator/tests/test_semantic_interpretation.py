"""
The semantic layer's deterministic core: the referee, the status computation, the display
separation, and the coherence checks.

Nothing here calls a model. That is the point — every property this file asserts is one that has to
hold no matter what the model says, and a test that needed the model to cooperate would be
asserting the wrong thing. The model's contribution is tested in `test_semantic_reasoning.py`,
against a stub that deliberately misbehaves.
"""

import pytest

from app.core.semantic.interpretation import (
    CONCEPT_COUNT,
    CONCEPT_DURATION,
    CONCEPT_IDENTIFIER,
    CONCEPT_PROPORTION,
    SCALE_ABSOLUTE,
    SCALE_NORMALIZED_COUNT,
    SCALE_PERCENT,
    SCALE_UNIT_INTERVAL,
    EvidenceItem,
    Contradiction,
    ObservedShape,
    Provenance,
    Reading,
    SemanticInterpretation,
    Status,
)


def _interp(reading, observed=None, **kwargs):
    return SemanticInterpretation(
        dataset_id="d", target="X", reading=reading,
        observed=observed or ObservedShape(count=100, minimum=0.0, maximum=1.0, median=0.5),
        **kwargs,
    )


class TestTheDataIsTheReferee:
    """A reading is a claim ABOUT a distribution, so the distribution gets the final word."""

    def test_a_unit_interval_reading_is_refuted_by_values_above_one(self):
        interpretation = _interp(
            Reading(label="a share", concept=CONCEPT_PROPORTION, scale=SCALE_UNIT_INTERVAL,
                    confidence=0.99),
            ObservedShape(count=10, minimum=0.0, maximum=43.7, median=12.0),
        )
        assert "reach 43.7" in interpretation.contradicts_observation()

    def test_a_refuted_reading_is_unresolved_however_confident_the_model_was(self):
        settled = _interp(
            Reading(label="a share", scale=SCALE_UNIT_INTERVAL, confidence=1.0),
            ObservedShape(count=10, minimum=0.0, maximum=43.7, median=12.0),
        ).settled()
        assert settled.status is Status.UNRESOLVED
        assert not settled.trusted, "an unresolved reading must never steer anything"

    def test_a_percent_reading_is_refuted_by_values_above_a_hundred(self):
        interpretation = _interp(
            Reading(label="pct", scale=SCALE_PERCENT, confidence=0.9),
            ObservedShape(count=10, minimum=0.0, maximum=430.0, median=12.0),
        )
        assert "430" in interpretation.contradicts_observation()

    def test_a_reading_consistent_with_its_data_is_not_refuted(self):
        interpretation = _interp(
            Reading(label="a share", scale=SCALE_UNIT_INTERVAL, confidence=0.9),
            ObservedShape(count=10, minimum=0.0, maximum=0.98, median=0.5),
        )
        assert interpretation.contradicts_observation() == ""

    def test_a_claimed_denominator_is_checked_against_the_actual_values(self):
        """The strongest claim a reading can make, so it gets the strictest check: 0.5 is not a
        whole multiple of 1/3, and asserting a denominator of 3 over it is simply false."""
        interpretation = _interp(
            Reading(label="count out of 3", scale=SCALE_NORMALIZED_COUNT, denominator=3,
                    confidence=0.9),
            ObservedShape(count=10, minimum=0.5, maximum=0.5, median=0.5, distinct=4),
        )
        assert "not a whole number" in interpretation.contradicts_observation()

    def test_a_correct_denominator_survives_the_check(self):
        interpretation = _interp(
            Reading(label="days out of 28", scale=SCALE_NORMALIZED_COUNT, denominator=28,
                    confidence=0.9),
            ObservedShape(count=10, minimum=1 / 28, maximum=22 / 28, median=9 / 28, distinct=22),
        )
        assert interpretation.contradicts_observation() == ""

    def test_absolute_scale_commits_to_no_range_and_so_cannot_be_refuted(self):
        interpretation = _interp(
            Reading(label="minutes", concept=CONCEPT_DURATION, scale=SCALE_ABSOLUTE, confidence=0.9),
            ObservedShape(count=10, minimum=-5.0, maximum=1e9, median=3.0),
        )
        assert interpretation.contradicts_observation() == ""


class TestStatusIsComputedNotAsserted:
    """Measured: with identical evidence at temperature 0.0 the model labelled the same reading
    `resolved` on one call and `uncertain` on the next, while confidence (0.97 / 0.96) and the
    ranked alternatives stayed put. `status` gates `trusted`, which gates whether a reading may
    steer a query plan — so it has to be a function of the evidence, not of that word."""

    def _corroborated(self, confidence, alternatives=(), contradictions=()):
        return _interp(
            Reading(label="a reading", scale=SCALE_ABSOLUTE, confidence=confidence),
            supporting=(EvidenceItem(kind="data", statement="values are bounded"),),
            alternatives=alternatives,
            contradictions=contradictions,
        ).settled()

    def test_high_confidence_with_corroboration_resolves(self):
        assert self._corroborated(0.9).status is Status.RESOLVED

    def test_moderate_confidence_is_probable_not_resolved(self):
        assert self._corroborated(0.6).status is Status.PROBABLE

    def test_low_confidence_stays_uncertain(self):
        assert self._corroborated(0.3).status is Status.UNCERTAIN

    def test_a_close_runner_up_blocks_resolution(self):
        """Two readings nearly as strong as each other IS an unsettled question, whatever
        confidence the winner carries on its own."""
        rivals = (Reading(label="the other one", confidence=0.8),)
        assert self._corroborated(0.9, alternatives=rivals).status is Status.UNCERTAIN

    def test_a_distant_runner_up_does_not_block_resolution(self):
        rivals = (Reading(label="the other one", confidence=0.2),)
        assert self._corroborated(0.9, alternatives=rivals).status is Status.RESOLVED

    def test_an_open_contradiction_forces_unresolved(self):
        open_clash = (Contradiction(between=("name", "data"), description="they disagree"),)
        assert self._corroborated(0.99, contradictions=open_clash).status is Status.UNRESOLVED

    def test_a_resolved_contradiction_does_not_block_resolution(self):
        """Detecting a contradiction and RESOLVING it is the best possible outcome, so it must not
        be penalised the way an open one is."""
        closed = (Contradiction(
            between=("name", "data"), description="name says count, data says fraction",
            resolution="a count stored normalized reconciles both",
        ),)
        assert self._corroborated(0.95, contradictions=closed).status is Status.RESOLVED

    def test_confidence_alone_without_corroboration_cannot_resolve(self):
        """A model asserting something with no supporting evidence of any kind is the exact shape
        of a fluent guess."""
        bare = _interp(Reading(label="a reading", scale=SCALE_ABSOLUTE, confidence=0.99)).settled()
        assert bare.status is Status.PROBABLE

    def test_the_same_evidence_always_produces_the_same_status(self):
        statuses = {self._corroborated(0.9).status for _ in range(25)}
        assert len(statuses) == 1

    def test_a_reading_with_no_label_is_never_trusted(self):
        assert not _interp(Reading(label="", confidence=1.0)).settled().trusted


class TestRawIsNeverMutated:
    """The system decides what a number MEANS and has no authority over what it IS. A display form
    that replaced the raw value would destroy the only thing a reader could use to catch it being
    wrong."""

    def _trusted(self, reading):
        return _interp(
            reading, supporting=(EvidenceItem(kind="data", statement="ok"),),
        ).settled()

    def test_a_fraction_keeps_its_raw_value_and_gains_a_percentage(self):
        shown = self._trusted(
            Reading(label="share", concept=CONCEPT_PROPORTION, scale=SCALE_UNIT_INTERVAL,
                    confidence=0.9)
        ).present(0.73)
        assert shown.startswith("0.73"), "the raw value must lead"
        assert "73%" in shown

    def test_a_normalized_count_keeps_its_raw_value_and_gains_the_count(self):
        shown = self._trusted(
            Reading(label="days", scale=SCALE_NORMALIZED_COUNT, denominator=28, confidence=0.9)
        ).present(0.75)
        assert shown.startswith("0.75")
        assert "21 of 28" in shown

    def test_an_untrusted_reading_transforms_nothing(self):
        """A belief the evidence has not established must not silently rescale what a user sees."""
        shaky = _interp(
            Reading(label="share", scale=SCALE_UNIT_INTERVAL, confidence=0.1),
        ).settled()
        assert shaky.present(0.73) == "0.73"

    def test_an_absolute_reading_adds_nothing(self):
        shown = self._trusted(
            Reading(label="minutes", concept=CONCEPT_DURATION, scale=SCALE_ABSOLUTE, confidence=0.9)
        ).present(14.2116)
        assert shown == "14.2116"


class TestOperationCoherence:
    def _trusted(self, concept, scale=SCALE_UNIT_INTERVAL):
        return _interp(
            Reading(label="a reading", concept=concept, scale=scale, confidence=0.9),
            supporting=(EvidenceItem(kind="data", statement="ok"),),
        ).settled()

    def test_summing_a_proportion_is_flagged(self):
        verdict = self._trusted(CONCEPT_PROPORTION).for_aggregate("sum")
        assert not verdict.ok
        assert "does not measure anything" in verdict.note

    def test_summing_a_proportion_is_not_blocked(self):
        """Warned, not refused. The system's semantic opinion becomes a liability the first time it
        is wrong, so it explains rather than obstructs."""
        assert not self._trusted(CONCEPT_PROPORTION).for_aggregate("sum").blocking

    def test_averaging_a_proportion_is_fine(self):
        assert self._trusted(CONCEPT_PROPORTION).for_aggregate("avg").ok

    def test_summing_a_duration_is_fine(self):
        assert self._trusted(CONCEPT_DURATION, SCALE_ABSOLUTE).for_aggregate("sum").ok

    def test_arithmetic_over_an_identifier_is_blocked(self):
        """The one case where any number returned would itself assert something false."""
        verdict = self._trusted(CONCEPT_IDENTIFIER, SCALE_ABSOLUTE).for_aggregate("avg")
        assert verdict.blocking

    def test_an_unknown_concept_gets_no_opinion(self):
        """A concept nobody anticipated must not be forced into the nearest familiar box —
        it simply gets fewer automatic checks."""
        assert self._trusted("thermal_flux_index", SCALE_ABSOLUTE).for_aggregate("sum").ok

    def test_an_untrusted_reading_never_blocks_anything(self):
        shaky = _interp(Reading(label="id", concept=CONCEPT_IDENTIFIER, confidence=0.1)).settled()
        assert shaky.for_aggregate("avg").ok


class TestResultCoherence:
    def _trusted(self, reading):
        return _interp(
            reading, supporting=(EvidenceItem(kind="data", statement="ok"),),
        ).settled()

    def test_a_result_outside_the_interpreted_scale_is_caught(self):
        verdict = self._trusted(
            Reading(label="share", scale=SCALE_UNIT_INTERVAL, confidence=0.9)
        ).for_result(43.7, "avg")
        assert not verdict.ok
        assert "outside the interpreted scale" in verdict.note

    def test_a_result_inside_the_interpreted_scale_passes(self):
        assert self._trusted(
            Reading(label="share", scale=SCALE_UNIT_INTERVAL, confidence=0.9)
        ).for_result(0.437, "avg").ok

    def test_a_fractional_sum_under_a_count_reading_is_caught(self):
        verdict = self._trusted(
            Reading(label="widgets", concept=CONCEPT_COUNT, scale=SCALE_ABSOLUTE, confidence=0.9)
        ).for_result(0.42, "sum")
        assert not verdict.ok
        assert "a fraction" in verdict.note

    def test_a_fractional_average_of_a_count_is_fine(self):
        """An average of whole numbers is legitimately fractional — 6.5 appointments per day is
        not a defect, and flagging it would make the check noise."""
        assert self._trusted(
            Reading(label="widgets", concept=CONCEPT_COUNT, scale=SCALE_ABSOLUTE, confidence=0.9)
        ).for_result(6.5, "avg").ok

    def test_a_missing_result_is_not_a_violation(self):
        assert self._trusted(
            Reading(label="share", scale=SCALE_UNIT_INTERVAL, confidence=0.9)
        ).for_result(None, "avg").ok


class TestTheStatement:
    def test_an_unresolved_contradiction_is_stated_rather_than_flattened(self):
        settled = _interp(
            Reading(label="a share", scale=SCALE_UNIT_INTERVAL, confidence=1.0),
            ObservedShape(count=10, minimum=0.0, maximum=43.7, median=12.0),
        ).settled()
        text = settled.statement()
        assert "could not be interpreted with confidence" in text
        assert "43.7" in text

    def test_an_established_reading_names_its_provenance(self):
        settled = _interp(
            Reading(label="minutes per day", scale=SCALE_ABSOLUTE, confidence=0.9),
            supporting=(EvidenceItem(kind="documentation", statement="catalogued"),),
            provenance=(Provenance.DOCUMENTED, Provenance.INVESTIGATED),
        ).settled()
        assert "documented" in settled.statement()
        assert "confirmed by investigation" in settled.statement()

    def test_no_reading_yields_an_honest_absence_not_a_guess(self):
        text = _interp(Reading(label="")).statement()
        assert "no interpretation was established" in text
        assert "as-is" in text


class TestRevision:
    def test_a_revision_records_what_it_overturned(self):
        first = _interp(Reading(label="a proportion", confidence=0.6))
        second = _interp(Reading(label="a count out of 28", confidence=0.95))
        revised = first.revised_to(second, "a probe measured the denominator")

        assert revised.version == 2
        assert revised.revised_from == "a proportion"
        assert revised.revision_reason == "a probe measured the denominator"
        assert revised.reading.label == "a count out of 28"


class TestSerialization:
    def test_a_full_interpretation_survives_a_round_trip(self):
        original = _interp(
            Reading(label="days out of 28", concept=CONCEPT_COUNT, unit="days",
                    scale=SCALE_NORMALIZED_COUNT, denominator=28, confidence=0.95,
                    rationale="every value is a multiple of 1/28"),
            alternatives=(Reading(label="a plain share", confidence=0.2),),
            supporting=(EvidenceItem(kind="investigation", statement="measured", source="probe"),),
            contradictions=(Contradiction(("name", "data"), "disagree", "reconciled"),),
            provenance=(Provenance.OBSERVED, Provenance.INVESTIGATED),
            investigations=("test_denominator() → 28",),
        ).settled()

        restored = SemanticInterpretation.from_payload("d", original.to_payload())

        assert restored.reading == original.reading
        assert restored.alternatives == original.alternatives
        assert restored.status == original.status
        assert restored.provenance == original.provenance
        assert restored.contradictions == original.contradictions
        assert restored.observed.maximum == original.observed.maximum

    def test_an_unknown_field_in_a_stored_payload_does_not_raise(self):
        """A schema change must degrade to a usable interpretation rather than emptying the cache
        for every dataset at once."""
        payload = _interp(Reading(label="x", confidence=0.5)).to_payload()
        payload["observed"]["some_future_statistic"] = 1
        payload["status"] = "a_status_that_does_not_exist"

        restored = SemanticInterpretation.from_payload("d", payload)
        assert restored.reading.label == "x"
        assert restored.status is Status.UNCERTAIN
