"""Unit tests for lago_billing_setup.py's pure pricing logic (build_graduated_ranges).

The network-calling functions (ensure_billable_metric/ensure_plan) were validated by hand
against a live local Lago instance while building this script — see their docstrings for the
two real API-shape facts that surfaced doing that (charges reference billable_metric_id, the
metric's Lago-assigned UUID, not billable_metric_code; a wrong field silently 404s as
"billable_metrics_not_found" rather than a clear 422). This file only covers the range-math,
which has no network dependency and is exactly the part most likely to have an off-by-one bug.

Run: pytest scripts/test_lago_billing_setup.py
"""

import importlib.util
import os

import pytest

_spec = importlib.util.spec_from_file_location(
    "lago_billing_setup", os.path.join(os.path.dirname(__file__), "lago_billing_setup.py")
)
lago_billing_setup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lago_billing_setup)

build_graduated_ranges = lago_billing_setup.build_graduated_ranges


class TestBuildGraduatedRanges:
    def test_first_range_is_free_up_to_included_hius(self):
        ranges = build_graduated_ranges(100)
        assert ranges[0] == {"from_value": 0, "to_value": 100, "per_unit_amount": "0.0", "flat_amount": "0.0"}

    def test_ranges_are_contiguous_with_no_gaps_or_overlaps(self):
        ranges = build_graduated_ranges(300)
        for prev, cur in zip(ranges, ranges[1:]):
            assert prev["to_value"] is not None  # only the last range may be open-ended
            assert cur["from_value"] == prev["to_value"] + 1

    def test_last_range_is_open_ended(self):
        ranges = build_graduated_ranges(1500)
        assert ranges[-1]["to_value"] is None

    def test_per_unit_rates_match_hiu_packs_in_declining_order(self):
        ranges = build_graduated_ranges(0)
        rates = [float(r["per_unit_amount"]) for r in ranges[1:]]  # skip the free range
        assert rates == sorted(rates, reverse=True)
        assert rates[0] == 0.100
        assert rates[-1] == 0.050

    def test_enterprise_negotiated_tier_is_excluded_from_ranges(self):
        """HIU_PACKS' 50000-unit tier has price_per_hiu=None (negotiated) — it must not produce
        a range with a None/invalid rate; the last priced tier (25000 @ 0.050) stays open-ended
        instead of trying to bound a further negotiated-only tier."""
        ranges = build_graduated_ranges(100)
        assert all(r["per_unit_amount"] != "None" for r in ranges)
        assert ranges[-1]["per_unit_amount"] == "0.0500"

    def test_different_included_hius_shift_every_boundary_but_keep_range_count(self):
        r_small = build_graduated_ranges(100)
        r_large = build_graduated_ranges(6000)
        assert len(r_small) == len(r_large)
        assert r_large[0]["to_value"] == 6000
        assert r_large[1]["from_value"] == 6001
