"""
Units come from outside the data; whether they are TRUE of the data is checked against it.

`MetricProfile` can infer a metric's shape from its own numbers but never its unit, because a
long-format export records none — the gap that produced "192.61 hours" for a metric measured in
minutes. A catalogue closes it. The risk a catalogue introduces is that an outside claim can be
wrong about this export, this version, or this configuration, and a wrong unit carrying a citation
is worse than an honest absence.

The seeded catalogue was written from an operator-supplied description of Epic Signal's
measurement families. That description says shares are "Percentage (%)". In this export they are
recorded 0–1, and `Days with Appointments` — which reads as a count of days — is a fraction
(0.04–0.79). Neither is visible from the catalogue, the metric name, or any prompt. Only the
distribution shows it.
"""

import pytest

from app.core.dataset_profile import KIND_CONTINUOUS, KIND_PROPORTION, MetricProfile
from app.core.metric_catalog import (
    SOURCE_VENDOR,
    MetricDefinition,
    load_catalogue,
    reconcile,
    resolve,
)


def _profile(name, minimum, maximum, kind=KIND_CONTINUOUS, median=1.0, count=100):
    return MetricProfile(name=name, count=count, minimum=minimum, maximum=maximum,
                         median=median, kind=kind)


class TestResolution:
    def test_real_metric_names_from_the_dataset_resolve(self):
        for name, expected in [
            ("Pajama Time", "minutes per 8 scheduled hours"),
            ("Time in In Basket per Day", "minutes per day"),
            ("Time in Notes per Appointment", "minutes per appointment"),
            ("Time in Notes per Note", "minutes per note"),
            ("Appointments per Day", "appointments per day"),
            ("Note Composition Method by Author - Manual", "share of notes composed this way"),
        ]:
            definition = resolve(name)
            assert definition is not None, name
            assert definition.unit == expected, name

    def test_a_metric_the_source_never_described_stays_undefined(self):
        """The supplied description covered eight families; this dataset has 385 metric names.
        Extrapolating past what the source actually said is how a catalogue starts inventing."""
        for name in ("Turnaround Time - Results", "Progress Note Length", "Proficiency Score"):
            assert resolve(name) is None, name

    def test_sub_metrics_of_a_timed_family_inherit_the_family_unit(self):
        definition = resolve("Time in In Basket per Day - Patient Calls")
        assert definition is not None and definition.unit == "minutes per day"


class TestReconciliationRefusesContradictions:
    """The mechanism only earns its place if it actually fires. These are the two real cases."""

    def test_a_percentage_claim_is_refused_when_the_data_is_a_proportion(self):
        """The literal operator claim — "Percentage (%)" — checked against this export.

        Encoded verbatim here rather than as-shipped, because the shipped rule was already
        corrected to `proportion` using the observed data. Without this test the refusal path would
        never run on real inputs and could rot unnoticed.
        """
        as_documented = MetricDefinition(
            pattern=r"^Percentage of ", unit="percentage (%)", family="rate",
            source=SOURCE_VENDOR, expects="percentage",
        )
        observed = _profile("Percentage of Time in System - Ambulatory", 0.0, 0.98,
                            kind=KIND_PROPORTION, median=0.73)

        checked = reconcile(observed, [as_documented])
        assert checked.definition is not None
        assert checked.agrees is False
        assert checked.usable is False
        assert "never exceed" in checked.conflict
        assert "proportion" in checked.conflict

    def test_a_proportion_claim_is_refused_when_values_exceed_one(self):
        claim = MetricDefinition(pattern=r"^Anything$", unit="share", family="rate",
                                 expects="proportion")
        checked = reconcile(_profile("Anything", 0.0, 14.51), [claim])
        assert checked.usable is False
        assert "14.51" in checked.conflict

    def test_a_non_negative_claim_is_refused_on_negative_data(self):
        claim = MetricDefinition(pattern=r"^Anything$", unit="minutes per day", family="time",
                                 expects="non_negative")
        checked = reconcile(_profile("Anything", -3.0, 10.0), [claim])
        assert checked.usable is False

    def test_an_agreeing_definition_is_accepted(self):
        checked = reconcile(_profile("Pajama Time", 0.0, 192.61, median=4.55))
        assert checked.usable is True
        assert checked.definition.unit == "minutes per 8 scheduled hours"

    def test_an_unmatched_metric_is_neither_accepted_nor_a_conflict(self):
        checked = reconcile(_profile("Turnaround Time - Results", 0.0, 780.0))
        assert checked.definition is None
        assert checked.usable is False
        assert checked.conflict == ""


class TestCaveatWording:
    def test_a_verified_unit_is_stated_with_its_provenance(self):
        profile = MetricProfile("Pajama Time", 784, 0.0, 192.61, 4.55, KIND_CONTINUOUS,
                                unit="minutes per 8 scheduled hours", unit_source=SOURCE_VENDOR)
        caveat = profile.caveat()
        assert "minutes per 8 scheduled hours" in caveat
        assert SOURCE_VENDOR in caveat

    def test_a_refused_claim_is_surfaced_not_silently_dropped(self):
        """A catalogue that disagrees with the data is a finding for whoever maintains it."""
        profile = MetricProfile("Percentage of X", 1147, 0.0, 0.98, 0.73, KIND_PROPORTION,
                                unit_conflict="catalogue calls this a percentage (0–100), but "
                                              "values never exceed 0.98")
        caveat = profile.caveat()
        assert "catalogue proposed one" in caveat or "catalogue calls this" in caveat

    def test_no_catalogue_entry_means_no_invented_unit(self):
        caveat = MetricProfile("Turnaround Time - Results", 987, 0.0076, 780.0, 3.67,
                               KIND_CONTINUOUS).caveat()
        assert "records no unit" in caveat
        for invented in ("hours", "minutes", "seconds", "days"):
            assert invented not in caveat.lower()


class TestCatalogueLoading:
    def test_a_customer_catalogue_overrides_the_seed(self, tmp_path):
        path = tmp_path / "catalogue.json"
        path.write_text('[{"pattern": "^Pajama Time$", "unit": "seconds per shift", '
                        '"family": "time", "expects": "non_negative"}]')
        catalogue = load_catalogue(path)
        assert resolve("Pajama Time", catalogue).unit == "seconds per shift"
        # ...while unrelated seeded rules survive.
        assert resolve("Time in Notes per Day", catalogue).unit == "minutes per day"

    def test_a_broken_catalogue_degrades_to_the_seed_rather_than_failing_ingestion(self, tmp_path):
        path = tmp_path / "broken.json"
        path.write_text("{ not json at all")
        catalogue = load_catalogue(path)
        assert resolve("Pajama Time", catalogue).unit == "minutes per 8 scheduled hours"

    def test_a_missing_path_is_simply_the_seed(self):
        assert load_catalogue(None) == load_catalogue(None)
        assert resolve("Pajama Time", load_catalogue(None)) is not None
