"""
Pure unit tests for app/core/dashboard_analytics.py — no database, no LLM. Fast, deterministic.
"""

from app.core.dashboard_analytics import (
    MIN_PEER_GROUP_SIZE,
    compute_outliers,
    compute_peer_comparison,
    compute_trend_series,
    percentile_rank,
    render_insight_cards,
)


def test_percentile_rank_of_median_value_in_odd_population():
    assert percentile_rank(3, [1, 2, 3, 4, 5]) == 50.0


def test_percentile_rank_of_max_value():
    assert percentile_rank(5, [1, 2, 3, 4, 5]) == 90.0  # 4 below, 1 equal -> (4+0.5)/5*100


def test_percentile_rank_handles_ties_by_averaging():
    # Two values tied at 3 in a population of 4 -> both get the same, averaged rank.
    assert percentile_rank(3, [1, 3, 3, 5]) == 50.0  # 1 below, 2 equal -> (1+1.0)/4*100


def test_percentile_rank_of_empty_population_is_neutral():
    assert percentile_rank(10, []) == 50.0


def test_peer_comparison_ranks_groups_by_mean_descending():
    rows = [
        {"dept": "Cardiology", "minutes": 40},
        {"dept": "Cardiology", "minutes": 44},
        {"dept": "Oncology", "minutes": 20},
        {"dept": "Oncology", "minutes": 22},
    ]
    result = compute_peer_comparison(rows, "dept", "minutes")
    assert [g.group for g in result] == ["Cardiology", "Oncology"]
    assert result[0].mean == 42.0
    assert result[0].n == 2
    assert result[0].percentile_among_peers == 75.0  # 0 below, 1 equal(itself) among 2 -> (0+0.5)/2*100


def test_peer_comparison_single_group_has_no_percentile():
    rows = [{"dept": "Cardiology", "minutes": 40}]
    result = compute_peer_comparison(rows, "dept", "minutes")
    assert result[0].percentile_among_peers is None


def test_peer_comparison_skips_rows_missing_the_metric():
    rows = [{"dept": "Cardiology", "minutes": 40}, {"dept": "Cardiology", "minutes": None}]
    result = compute_peer_comparison(rows, "dept", "minutes")
    assert result[0].n == 1


def test_outliers_skips_groups_below_min_peer_size():
    assert MIN_PEER_GROUP_SIZE == 5
    rows = [{"dept": "Cardiology", "minutes": v} for v in [10, 90, 50, 55]]  # only 4 peers
    assert compute_outliers(rows, "dept", "minutes", entity_column=None) == []


def test_outliers_flags_the_low_end_within_a_large_enough_peer_group():
    rows = [{"dept": "Cardiology", "minutes": v} for v in [50, 51, 49, 52, 48, 5]]
    outliers = compute_outliers(rows, "dept", "minutes", entity_column=None)
    assert any(o.value == 5 and o.direction == "below" for o in outliers)
    low = next(o for o in outliers if o.value == 5)
    assert low.percentile <= 10.0
    assert low.deviation_pct < 0


def test_outliers_entity_uses_provider_identifier_column_when_present():
    # The "entity" value is whatever's already in the row for that column — this proves the
    # function pulls it as-is (which, in a real ingested dataset, is already a phi_tok_... token)
    # rather than looking anywhere else or deriving a name.
    rows = [
        {"dept": "Cardiology", "provider": f"phi_tok_{i}", "minutes": v}
        for i, v in enumerate([50, 51, 49, 52, 48, 5])
    ]
    outliers = compute_outliers(rows, "dept", "minutes", entity_column="provider")
    low = next(o for o in outliers if o.value == 5)
    assert low.entity.startswith("phi_tok_")


def test_outliers_entity_falls_back_to_group_when_no_entity_column():
    rows = [{"dept": "Cardiology", "minutes": v} for v in [50, 51, 49, 52, 48, 5]]
    outliers = compute_outliers(rows, "dept", "minutes", entity_column=None)
    low = next(o for o in outliers if o.value == 5)
    assert low.entity == "Cardiology"


def test_trend_series_one_point_per_dataset_per_group():
    datasets_with_rows = [
        ("ds-1", "2026-01-01", [{"dept": "Cardiology", "minutes": 40}, {"dept": "Cardiology", "minutes": 44}]),
        ("ds-2", "2026-02-01", [{"dept": "Cardiology", "minutes": 30}]),
    ]
    points = compute_trend_series(datasets_with_rows, "dept", "minutes")
    assert len(points) == 2
    assert points[0].period_label == "2026-01-01"
    assert points[0].value == 42.0
    assert points[1].value == 30.0


def test_insight_cards_never_interpolate_entity_or_raw_value_into_text():
    from app.core.dashboard_analytics import OutlierEntry

    outliers = {
        "minutes": [
            OutlierEntry(
                entity="phi_tok_super_secret_value",
                group="Cardiology",
                metric="minutes",
                value=5.0,
                peer_median=50.0,
                percentile=5.0,
                deviation_pct=-90.0,
                direction="below",
            )
        ]
    }
    cards = render_insight_cards(outliers, {"minutes": "Documentation Time"}, "Department")
    assert len(cards) == 1
    # The card names the metric and the group, both real vocabulary — but never the entity token
    # or the raw numeric value, which is the whole point: nothing here needs resolving.
    assert "phi_tok_super_secret_value" not in cards[0].text
    assert "Documentation Time" in cards[0].text
    assert "Cardiology" in cards[0].text


def test_insight_cards_generate_nothing_when_no_outliers():
    assert render_insight_cards({}, {}, None) == []
