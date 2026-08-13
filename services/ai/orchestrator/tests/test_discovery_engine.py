"""
Proactive discovery (app/core/tabular_query_engine.py's discovery section) — the "give me the data,
I'll find the signals that matter" path. Pure functions over already-fetched aggregate rows, so
these are fast and fully deterministic; the SQL that produces those rows is exercised end to end by
test_tabular_connector.py's cohort tests.

Every rule here exists because the first implementation produced confident, worthless output on a
real 385-metric dataset (2026-08-10). Each test pins one of those failures.
"""

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import math

from app.core.tabular_query_engine import (
    MAX_ZERO_FRACTION_FOR_ANCHOR,
    DiscoveredSignal,
    distribution_facts,
    format_discovery_report,
    metric_family,
    pick_anchor_metrics,
    signals_from_contrast,
)


def _scan_row(metric, n=100, mean=10.0, median=10.0, stddev=2.0, q1=8.0, q3=12.0, zeros=0):
    """Shape matches build_distribution_scan_statement's SELECT exactly."""
    return (metric, n, mean, median, stddev, q1, q3, zeros)


class TestMetricFamily:
    def test_splits_on_the_parent_child_separator(self):
        assert metric_family("QuickActions Used per Message - CC Charts") == "QuickActions Used per Message"
        assert metric_family("QuickActions Used per Message - Patient Calls") == "QuickActions Used per Message"

    def test_a_standalone_metric_is_its_own_family(self):
        assert metric_family("Pajama Time") == "Pajama Time"


class TestDistributionFacts:
    def test_uses_a_bounded_robust_dispersion_not_stddev_over_mean(self):
        """The original implementation ranked by stddev/mean, which explodes as the mean nears
        zero — that is what filled the live anchor list with near-empty niche metrics. The
        quartile coefficient of dispersion is bounded to [0,1] and cannot blow up that way."""
        rows = [_scan_row("tiny", mean=0.0001, median=0.0001, stddev=0.01, q1=0.00005, q3=0.00015)]
        fact = distribution_facts(rows)[0]
        assert 0.0 <= fact.dispersion <= 1.0

    def test_records_the_zero_fraction(self):
        rows = [_scan_row("mostly_zero", n=100, zeros=90)]
        assert distribution_facts(rows)[0].zero_fraction == 0.9

    def test_drops_metrics_with_too_few_observations(self):
        assert distribution_facts([_scan_row("thin", n=3)], min_n=30) == []


class TestPickAnchorMetrics:
    def test_excludes_metrics_that_are_mostly_zero(self):
        """A metric 90% of entities score zero on splits "recorded anything" from "didn't" — a
        data-coverage fact wearing a performance-signal costume."""
        rows = [
            _scan_row("mostly_zero", n=100, zeros=90, q1=0.0, q3=1.0),
            _scan_row("real_metric", n=100, q1=5.0, q3=15.0),
        ]
        anchors = pick_anchor_metrics(distribution_facts(rows))
        assert "mostly_zero" not in anchors
        assert "real_metric" in anchors

    def test_excludes_metrics_whose_median_is_zero(self):
        rows = [_scan_row("zero_median", median=0.0, q1=0.0, q3=2.0)]
        assert pick_anchor_metrics(distribution_facts(rows)) == []

    def test_picks_only_one_anchor_per_metric_family(self):
        """Six near-identical siblings would produce six near-identical reports."""
        rows = [
            _scan_row("Fam - A", q1=1.0, q3=19.0),
            _scan_row("Fam - B", q1=1.0, q3=18.0),
            _scan_row("Fam - C", q1=1.0, q3=17.0),
            _scan_row("Other", q1=2.0, q3=10.0),
        ]
        anchors = pick_anchor_metrics(distribution_facts(rows), limit=5)
        assert len([a for a in anchors if a.startswith("Fam - ")]) == 1
        assert "Other" in anchors

    def test_respects_the_limit(self):
        rows = [_scan_row(f"M{i}", q1=1.0, q3=1.0 + i) for i in range(1, 20)]
        assert len(pick_anchor_metrics(distribution_facts(rows), limit=4)) == 4


def _contrast(metric, cohort, rest, cohort_n=30, rest_n=1000):
    """Shape matches build_cohort_statement's SELECT exactly."""
    return (metric, cohort, rest, cohort_n, rest_n)


class TestSignalsFromContrast:
    def test_excludes_siblings_of_the_anchor_as_tautological(self):
        """Live failure: the top "discovery" was that clinicians who use one QuickAction also use
        other QuickActions. True, and worthless."""
        rows = [
            _contrast("QuickActions Used per Message - Patient Calls", 0.03, 0.002),
            _contrast("Time in Notes per Day", 60.0, 30.0),
        ]
        signals = signals_from_contrast(
            "QuickActions Used per Message - Staff Message", "highest", 30, rows
        )
        assert [s.contrast_metric for s in signals] == ["Time in Notes per Day"]

    def test_excludes_non_substantive_contrast_metrics(self):
        """0.002 -> 0.038 is "+1797%" and reads as the strongest finding in the dataset while both
        numbers sit at noise level. Relative difference needs a real baseline to mean anything."""
        rows = [
            _contrast("noise_metric", 0.038, 0.002),
            _contrast("real_metric", 60.0, 30.0),
        ]
        signals = signals_from_contrast(
            "anchor", "highest", 30, rows, substantive_metrics={"real_metric"}
        )
        assert [s.contrast_metric for s in signals] == ["real_metric"]

    def test_excludes_the_anchor_itself(self):
        rows = [_contrast("anchor", 99.0, 1.0), _contrast("other", 60.0, 30.0)]
        assert "anchor" not in [s.contrast_metric for s in signals_from_contrast("anchor", "highest", 30, rows)]

    def test_enforces_cohort_coverage(self):
        """Reported by 5 of a 30-strong cohort is not a population finding."""
        rows = [_contrast("thin", 60.0, 30.0, cohort_n=5)]
        assert signals_from_contrast("anchor", "highest", 30, rows) == []

    def test_ignores_immaterial_differences(self):
        rows = [_contrast("flat", 30.1, 30.0)]
        assert signals_from_contrast("anchor", "highest", 30, rows) == []

    def test_ranks_by_absolute_relative_difference(self):
        rows = [
            _contrast("small", 33.0, 30.0),
            _contrast("big", 90.0, 30.0),
            _contrast("big_negative", 3.0, 30.0),
        ]
        signals = signals_from_contrast("anchor", "highest", 30, rows)
        # big = (90-30)/30 = +200%; big_negative = (3-30)/30 = -90%; small = +10%.
        # Magnitude ranks them 200 > 90 > 10 — sign is irrelevant to how notable a gap is.
        assert [s.contrast_metric for s in signals] == ["big", "big_negative", "small"]

    def test_reports_direction_faithfully(self):
        rows = [_contrast("lower_in_cohort", 10.0, 30.0)]
        signal = signals_from_contrast("anchor", "lowest", 30, rows)[0]
        assert signal.relative_difference < 0
        assert "lower" in signal.headline


class TestDiscoveryReport:
    def _facts(self):
        return distribution_facts([
            _scan_row("skewed", n=100, mean=20.0, median=2.0, q1=1.0, q3=9.0),
            _scan_row("degenerate", n=100, mean=7.7, median=0.0006, q1=0.0, q3=0.001, zeros=80),
            _scan_row("normal", n=100, mean=10.0, median=10.0),
        ])

    def _signals(self):
        return [DiscoveredSignal(
            headline="h", anchor_metric="Pajama Time", contrast_metric="Time Outside Scheduled Hours",
            cohort_value=72.0, rest_value=23.0, relative_difference=2.13, coverage=30, direction="highest",
        )]

    def test_reports_the_signal_with_both_sides_and_coverage(self):
        report = format_discovery_report("DS", "Clinician", self._signals(), self._facts(), 1146, 1)
        assert "Time Outside Scheduled Hours" in report
        assert "72" in report and "23" in report and "n=30" in report

    def test_flags_genuine_skew_but_not_degenerate_zero_inflated_metrics(self):
        """Live failure: an unbounded skew warning surfaced a "12337x" ratio on a metric whose
        median was 0.0006 — technically true, analytically useless."""
        report = format_discovery_report("DS", "Clinician", self._signals(), self._facts(), 1146, 1)
        assert "skewed" in report
        assert "degenerate" not in report

    def test_always_states_association_not_causation(self):
        report = format_discovery_report("DS", "Clinician", self._signals(), self._facts(), 1146, 1)
        assert "not proven causes" in report

    def test_names_the_single_period_limitation_when_there_is_one_period(self):
        report = format_discovery_report("DS", "Clinician", self._signals(), self._facts(), 1146, 1)
        assert "1 reporting period" in report

    def test_omits_the_period_limitation_once_a_second_period_exists(self):
        report = format_discovery_report("DS", "Clinician", self._signals(), self._facts(), 1146, 2)
        assert "Only **2 reporting period" not in report
        assert "nothing here can show a trend" not in report
        # And the recommendation stops speaking hypothetically about data that already exists.
        assert "A second reporting period would then allow" not in report
        assert "across the loaded periods" in report

    def test_degrades_honestly_when_nothing_clears_the_bar(self):
        report = format_discovery_report("DS", "Clinician", [], self._facts(), 1146, 1)
        assert "No difference" in report
        assert "Recommended next investigation" not in report

    def test_never_repeats_the_same_contrast_metric_under_different_anchors(self):
        dup = [
            DiscoveredSignal(headline="h", anchor_metric="A", contrast_metric="Same",
                             cohort_value=9, rest_value=3, relative_difference=2.0, coverage=30,
                             direction="highest"),
            DiscoveredSignal(headline="h", anchor_metric="B", contrast_metric="Same",
                             cohort_value=8, rest_value=3, relative_difference=1.6, coverage=30,
                             direction="highest"),
        ]
        report = format_discovery_report("DS", "Clinician", dup, self._facts(), 1146, 1)
        assert report.count("**1.") == 1
        assert "**2." not in report


class TestFindSubstitutedDimension:
    """The deterministic semantic guard: did the plan answer the dimension the question named?
    Fixes the live failure where "which SPECIALTY..." came back grouped by `Department` with
    nothing disclosing the swap — a right number answering the wrong question."""

    def _col(self, name, classification="non_identifying"):
        from app.models.structured_dataset import StructuredDatasetColumn
        import uuid as _u
        return StructuredDatasetColumn(
            dataset_id=_u.uuid4(), column_name=name, inferred_type="string",
            classification=classification, transform_strategy="passthrough",
        )

    def test_detects_a_real_substitution(self):
        from app.core.tabular_query_engine import find_substituted_dimension
        cols = [self._col("Specialty"), self._col("Department")]
        assert find_substituted_dimension(
            "which specialty has the highest average?", "Department", cols
        ) == "Specialty"

    def test_no_conflict_when_the_plan_used_what_was_asked(self):
        from app.core.tabular_query_engine import find_substituted_dimension
        cols = [self._col("Specialty"), self._col("Department")]
        assert find_substituted_dimension("by specialty please", "Specialty", cols) is None

    def test_no_conflict_when_the_question_names_no_dimension(self):
        from app.core.tabular_query_engine import find_substituted_dimension
        cols = [self._col("Specialty"), self._col("Department")]
        assert find_substituted_dimension("what is the average?", "Department", cols) is None

    def test_the_metric_being_measured_is_not_a_grouping_request(self):
        """Regression for a bug this guard itself introduced, caught by the PHI test: "who
        generates the most revenue?" names `revenue` as the thing to MEASURE. Without excluding
        it, the guard "corrected" a correct group_by=Provider Name into group_by=revenue —
        producing rows grouped by revenue values, and silently dropping the protected entity
        tokens the PHI test was watching for. A safety guard that manufactures the wrong answer is
        worse than no guard."""
        from app.core.tabular_query_engine import find_substituted_dimension
        cols = [self._col("Provider Name", "provider_identifier"), self._col("revenue")]
        assert find_substituted_dimension(
            "who generates the most revenue?", "Provider Name", cols, exclude={"revenue"}
        ) is None

    def test_long_format_carrier_columns_are_not_grouping_requests(self):
        from app.core.tabular_query_engine import find_substituted_dimension
        cols = [self._col("Metric"), self._col("Value"), self._col("Department")]
        assert find_substituted_dimension(
            "what is the average value for that metric?", "Department", cols,
            exclude={"Metric", "Value"},
        ) is None


class TestFindOmittedDimension:
    """The substitution guard's other half. A plan that groups by nothing while the question named
    a dimension answers a strictly smaller question than the one asked — and unlike a substitution,
    which at least produces a table someone might notice is wrong, this produces a single confident
    number that looks complete. Live failure: "how many unique clinicians, and how are they
    distributed across specialties, departments, or other peer groups?" answered `1146` and stopped.
    """

    def _col(self, name, classification="non_identifying"):
        from app.models.structured_dataset import StructuredDatasetColumn
        import uuid as _u
        return StructuredDatasetColumn(
            dataset_id=_u.uuid4(), column_name=name, inferred_type="string",
            classification=classification, transform_strategy="passthrough",
        )

    def _plan(self, **kwargs):
        from app.core.tabular_query_engine import AggregationPlan
        return AggregationPlan(can_answer=True, aggregate="count_distinct", **kwargs)

    def test_detects_a_dropped_breakdown(self):
        from app.core.tabular_query_engine import find_omitted_dimension
        cols = [self._col("Clinician Name", "provider_identifier"), self._col("Specialty")]
        plan = self._plan(metric="Clinician Name", group_by=None)
        assert find_omitted_dimension(
            "how many clinicians, and how are they distributed across specialties?", plan, cols,
            exclude={"Clinician Name"},
        ) == "Specialty"

    def test_a_grouped_plan_has_omitted_nothing(self):
        from app.core.tabular_query_engine import find_omitted_dimension
        cols = [self._col("Specialty"), self._col("Department")]
        plan = self._plan(metric="x", group_by="Specialty")
        assert find_omitted_dimension("how many by specialty?", plan, cols) is None


    def test_a_question_naming_no_dimension_asks_for_no_breakdown(self):
        from app.core.tabular_query_engine import find_omitted_dimension
        cols = [self._col("Specialty"), self._col("Department")]
        plan = self._plan(metric="x", group_by=None)
        assert find_omitted_dimension("how many clinicians are there?", plan, cols) is None

    def test_a_column_the_plan_filters_on_is_not_a_breakdown_request(self):
        """"...in the Neurology department" names `Department` to NARROW the population, not to
        split it. Treating that as a dropped breakdown would answer a question nobody asked and
        make a deliberately focused query sprawl."""
        from app.core.tabular_query_engine import find_omitted_dimension, AggregationFilter
        cols = [self._col("Specialty"), self._col("Department")]
        plan = self._plan(
            metric="x", group_by=None,
            filters=[AggregationFilter(column="Department", value="Neurology")],
        )
        assert find_omitted_dimension(
            "how many clinicians in the neurology department?", plan, cols
        ) is None

    def test_the_measure_is_not_a_breakdown_request(self):
        """Same trap the substitution guard fell into: the thing being counted is named by every
        question that counts it."""
        from app.core.tabular_query_engine import find_omitted_dimension
        cols = [self._col("Clinician Name", "provider_identifier"), self._col("Specialty")]
        plan = self._plan(metric="Clinician Name", group_by=None)
        assert find_omitted_dimension(
            "how many distinct clinician names are there?", plan, cols, exclude={"Clinician Name"},
        ) is None


class TestGroupedResultContext:
    """A breakdown without its overall figure has no denominator, and a top-N list that does not
    say it is a top N reads as the whole picture. Both were live failures on the same question."""

    def _validated(self, group_by=None, limit=None, aggregate="count_distinct"):
        from app.core.tabular_query_engine import AggregateOp, ValidatedAggregation
        return ValidatedAggregation(
            aggregate=AggregateOp(aggregate), value_column="Clinician Name",
            metric_label="Clinician Name", group_by=group_by, filters=[], limit=limit,
            order_direction="desc",
        )

    def test_the_overall_figure_is_stated_under_every_breakdown(self):
        from app.core.tabular_query_engine import format_result
        text = format_result(
            self._validated(group_by="Specialty"),
            [("Orthopaedic Surgery", 152, 19230), ("Family Medicine", 77, 12659)],
            overall=1146, total_groups=2,
        )
        assert "Overall (all groups combined): 1146" in text

    def test_a_truncated_breakdown_says_how_much_is_missing(self):
        from app.core.tabular_query_engine import format_result
        text = format_result(
            self._validated(group_by="Specialty", limit=10),
            [(f"S{i}", 100 - i, 1000) for i in range(10)],
            overall=1146, total_groups=73,
        )
        assert "showing the top 10 of 73" in text

    def test_a_complete_breakdown_claims_no_truncation(self):
        from app.core.tabular_query_engine import format_result
        text = format_result(
            self._validated(group_by="Specialty"),
            [("A", 5, 50), ("B", 3, 30)], overall=8, total_groups=2,
        )
        assert "showing the top" not in text

    def test_parts_summing_above_the_whole_is_explained_not_hidden(self):
        """A clinician working in two specialties is one distinct clinician overall and one in
        each group, so the parts legitimately exceed the whole. Presenting both numbers with no
        explanation looks like an arithmetic error in the product."""
        from app.core.tabular_query_engine import format_result
        text = format_result(
            self._validated(group_by="Specialty"),
            [("Cardiology", 700, 7000), ("Neurology", 500, 5000)],
            overall=1000, total_groups=2,
        )
        assert "1200" in text and "more than one" in text

    def test_a_truncated_breakdown_makes_no_reconciliation_claim(self):
        """A top-N slice sums to less than the whole by construction, so the note would be
        meaningless — and stating it on partial data would invent an inconsistency."""
        from app.core.tabular_query_engine import format_result
        text = format_result(
            self._validated(group_by="Specialty", limit=2),
            [("Cardiology", 700, 7000), ("Neurology", 500, 5000)],
            overall=1000, total_groups=73,
        )
        assert "more than one" not in text

    def test_an_ungrouped_result_is_unchanged(self):
        from app.core.tabular_query_engine import format_result
        text = format_result(self._validated(), [(1146,)])
        assert "1146" in text
        assert "Overall (all groups combined)" not in text


class TestHeadNounMatching:
    """`question_names_dimension` used to match on ANY shared token, which made a question about
    clinicians name the column `Clinician Type`. Locking the head-noun rule down in both
    directions, because loosening it again would restore a wrong answer that looks right."""

    def test_a_shared_qualifier_alone_does_not_name_a_column(self):
        from app.core.tabular_query_engine import question_names_dimension
        assert question_names_dimension("how many unique clinicians are there?", "Clinician Type") is False
        assert question_names_dimension("how many unique clinicians are there?", "Clinician Name") is False

    def test_the_head_noun_names_the_column(self):
        from app.core.tabular_query_engine import question_names_dimension
        assert question_names_dimension("break it down by clinician type", "Clinician Type") is True
        assert question_names_dimension("which specialties?", "Specialty") is True
        assert question_names_dimension("across departments", "Department") is True

    def test_all_tokens_present_also_names_the_column(self):
        from app.core.tabular_query_engine import question_names_dimension
        assert question_names_dimension(
            "what is the reporting period start?", "Reporting Period Start Date"
        ) is False
        assert question_names_dimension(
            "show the reporting period start date", "Reporting Period Start Date"
        ) is True

    def test_the_earliest_dimension_named_wins_not_the_first_column_stored(self):
        """"...across specialties, departments, or other peer groups" names two. Which one gets
        used must follow the question, not the order Postgres returned the columns in."""
        from app.core.tabular_query_engine import find_omitted_dimension, AggregationPlan
        from app.models.structured_dataset import StructuredDatasetColumn
        import uuid as _u

        def col(name):
            return StructuredDatasetColumn(
                dataset_id=_u.uuid4(), column_name=name, inferred_type="string",
                classification="non_identifying", transform_strategy="passthrough",
            )

        question = "how many clinicians, and how are they distributed across specialties, departments?"
        plan = AggregationPlan(can_answer=True, aggregate="count_distinct", metric="Clinician Name")
        # Same columns, opposite storage order — the answer must not change.
        assert find_omitted_dimension(question, plan, [col("Department"), col("Specialty")]) == "Specialty"
        assert find_omitted_dimension(question, plan, [col("Specialty"), col("Department")]) == "Specialty"

    def test_singular_overlap_reads_as_english(self):
        from app.core.tabular_query_engine import AggregateOp, ValidatedAggregation, format_result

        text = format_result(
            ValidatedAggregation(
                aggregate=AggregateOp.COUNT_DISTINCT, value_column="Clinician Name",
                metric_label="Clinician Name", group_by="Clinician Type", filters=[], limit=None,
                order_direction="desc",
            ),
            [("PHYSICIAN", 781, 10), ("FELLOW", 366, 10)],
            overall=1146, total_groups=2,
        )
        assert "1 of them appears under more than one" in text
        assert "1 of them appear " not in text


class TestDirectionalBalance:
    """A cohort that is lower on 76% of everything has not revealed fifteen behaviours; it has
    revealed one activity level fifteen times. Measured on real data: the highest-after-hours
    cohort split 91/94 (genuinely behavioural), the lowest-In-Basket cohort 88/116 one way."""

    def _query(self):
        from app.core.tabular_query_engine import ValidatedCohortComparison
        return ValidatedCohortComparison(
            cohort_metric="Time in In Basket per Day", entity_column="Clinician Name",
            direction="lowest", cohort_size=20,
            metric_name_column="Metric", metric_value_column="Value",
        )

    def _contrasts(self, n_lower, n_higher):
        # (abs_rel, rel, metric, cohort_avg, rest_avg, cohort_n)
        out = [(0.5, -0.5, f"low{i}", 1.0, 2.0, 20) for i in range(n_lower)]
        out += [(0.5, 0.5, f"high{i}", 2.0, 1.0, 20) for i in range(n_higher)]
        return out

    def test_a_one_directional_cohort_is_called_out(self):
        from app.core.tabular_query_engine import _directional_balance_note
        note = _directional_balance_note(self._contrasts(88, 28), self._query())
        assert "one finding, not many" in note
        assert "76%" in note

    def test_a_balanced_cohort_gets_no_warning(self):
        """The real after-hours cohort. Its differences are specific and must not be discounted."""
        from app.core.tabular_query_engine import _directional_balance_note
        assert _directional_balance_note(self._contrasts(91, 94), self._query()) == ""

    def test_too_few_comparisons_to_claim_a_pattern(self):
        from app.core.tabular_query_engine import _directional_balance_note
        assert _directional_balance_note(self._contrasts(5, 0), self._query()) == ""

    def test_the_warning_triggers_on_uniformly_higher_cohorts_too(self):
        from app.core.tabular_query_engine import _directional_balance_note
        note = _directional_balance_note(self._contrasts(10, 90), self._query())
        assert "higher on 90%" in note

    def test_it_reaches_the_rendered_answer(self):
        from app.core.tabular_query_engine import format_cohort_result
        rows = [(f"m{i}", 1.0, 5.0, 20, 900) for i in range(30)]
        text = format_cohort_result(self._query(), rows)
        assert "one finding, not many" in text


class TestAnchorDiversity:
    """Ranking purely by effect size let ONE anchor supply every slot in the report — six true
    findings that were six views of a single relationship, read as six independent leads."""

    def _signal(self, anchor, contrast, rel):
        from app.core.tabular_query_engine import DiscoveredSignal
        return DiscoveredSignal(
            headline=f"{contrast} under {anchor}", anchor_metric=anchor,
            contrast_metric=contrast, direction="highest",
            cohort_value=10.0, rest_value=1.0, relative_difference=rel, coverage=30,
        )

    def _facts(self):
        from app.core.tabular_query_engine import DistributionFact
        return [DistributionFact(
            metric="m", n=100, mean=1.0, median=1.0, stddev=0.1, q1=0.5, q3=1.5,
            zero_fraction=0.0, dispersion=0.5, skew_ratio=1.0,
        )]

    def test_one_anchor_cannot_fill_the_whole_report(self):
        from app.core.tabular_query_engine import MAX_SIGNALS_PER_ANCHOR, format_discovery_report

        signals = [self._signal("Anchor A", f"c{i}", 10.0 - i) for i in range(6)]
        signals += [self._signal("Anchor B", "c-b", 0.5)]
        report = format_discovery_report("DS", "Clinician", signals, self._facts(), 1146, 1)

        # Counted over the numbered signal lines only — the closing "next investigation" section
        # legitimately names the strongest anchor again.
        signal_lines = [ln for ln in report.splitlines() if ln.startswith("**") and "average" in ln]
        assert sum("Anchor A" in ln for ln in signal_lines) == MAX_SIGNALS_PER_ANCHOR
        assert any("Anchor B" in ln for ln in signal_lines), (
            "a weaker anchor must still get a slot once the cap frees one"
        )

    def test_strength_order_still_decides_within_an_anchor(self):
        from app.core.tabular_query_engine import format_discovery_report

        signals = [self._signal("Anchor A", "weak", 0.2), self._signal("Anchor A", "strong", 9.0)]
        signals.sort(key=lambda s: -abs(s.relative_difference))
        report = format_discovery_report("DS", "Clinician", signals, self._facts(), 1146, 1)
        assert report.index("strong") < report.index("weak")


class TestFindUnknownDimension:
    """The third form of the same defect, and the one that had been covered by accident.

    A question asking to break results down by something the dataset HAS NO COLUMN FOR used to be
    caught only because the classifier tended to decline it and the sample path then refused the
    superlative. Giving the planner semantic context about the metric removed that accident — it
    became confident enough to compute a real `avg(Pajama Time)` and drop
    `totally_made_up_dimension` in silence. A correct number answering a question nobody asked.

    Precision matters more than recall here: firing on a real dimension would tell a user their own
    column does not exist, so every check below that expects `None` is guarding against that.
    """

    def _col(self, name, classification="non_identifying"):
        from app.models.structured_dataset import StructuredDatasetColumn
        import uuid as _u
        return StructuredDatasetColumn(
            dataset_id=_u.uuid4(), column_name=name, inferred_type="string",
            classification=classification, transform_strategy="passthrough",
        )

    def _plan(self, group_by=None):
        from app.core.tabular_query_engine import AggregationPlan
        return AggregationPlan(can_answer=True, aggregate="avg", metric="Pajama Time",
                               group_by=group_by)

    @property
    def _cols(self):
        return [self._col("Department"), self._col("Specialty"),
                self._col("Clinician Name", "provider_identifier")]

    def test_a_dimension_the_dataset_lacks_is_reported(self):
        from app.core.tabular_query_engine import find_unknown_dimension
        assert find_unknown_dimension(
            "Which totally_made_up_dimension has the highest average Pajama Time?",
            self._plan(), self._cols, metric_names=["Pajama Time"],
        ) == "totally_made_up_dimension"

    def test_a_plausible_but_absent_dimension_is_reported(self):
        from app.core.tabular_query_engine import find_unknown_dimension
        assert find_unknown_dimension(
            "Which zodiac sign has the highest Pajama Time?",
            self._plan(), self._cols, metric_names=["Pajama Time"],
        ) == "zodiac sign"

    def test_a_real_dimension_is_never_reported(self):
        from app.core.tabular_query_engine import find_unknown_dimension
        for question in (
            "Which department has the highest average Pajama Time?",
            "Which specialties have the highest average Pajama Time?",
        ):
            assert find_unknown_dimension(
                question, self._plan(), self._cols, metric_names=["Pajama Time"]
            ) is None, question

    def test_a_partial_match_on_a_real_column_is_never_reported(self):
        """`Clinician Name` is a real column and "clinician" is how anyone refers to it. The
        stricter `question_names_dimension` head-noun rule correctly declines that match for ITS
        purpose, and reusing it here declared a real column nonexistent."""
        from app.core.tabular_query_engine import find_unknown_dimension
        assert find_unknown_dimension(
            "Which clinician has the highest Pajama Time?",
            self._plan(), self._cols, metric_names=["Pajama Time"],
        ) is None

    def test_a_metric_name_is_not_a_missing_dimension(self):
        from app.core.tabular_query_engine import find_unknown_dimension
        assert find_unknown_dimension(
            "Which metric is the most skewed?", self._plan(),
            self._cols + [self._col("Metric")], metric_names=["Pajama Time"],
        ) is None

    def test_a_question_asking_for_no_breakdown_is_left_alone(self):
        from app.core.tabular_query_engine import find_unknown_dimension
        assert find_unknown_dimension(
            "What is the average Pajama Time?", self._plan(), self._cols,
        ) is None

    def test_an_already_grouped_plan_is_left_alone(self):
        from app.core.tabular_query_engine import find_unknown_dimension
        assert find_unknown_dimension(
            "Which totally_made_up_dimension has the highest average Pajama Time?",
            self._plan(group_by="Department"), self._cols,
        ) is None
