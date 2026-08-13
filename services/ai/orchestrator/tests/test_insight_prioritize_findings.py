"""The findings-ranking policy is the contract — exact severity ordering, exact join behavior.
Mirrors test_executive_priority.py in spirit and structure: the policy IS the product."""

from app.fabric.insight import prioritize_findings


def _finding_row(
    dataset_id: str,
    findings: list[dict] | None = None,
    display_name: str | None = None,
    report_type: str = "other",
    error: str | None = None,
) -> dict:
    return {
        "item": {"dataset_id": dataset_id},
        "output": None
        if error
        else {
            "dataset_id": dataset_id,
            "display_name": display_name or dataset_id,
            "report_type": report_type,
            "findings": findings or [],
        },
        "error": error,
        "approval_required": False,
    }


def _finding(impact_score: str, confidence: float = 0.5, narrative: str = "n") -> dict:
    return {
        "narrative": narrative,
        "impact_score": impact_score,
        "confidence": confidence,
        "business_impact": "",
        "clinical_impact": "",
    }


def test_empty_input_returns_empty_output():
    result = prioritize_findings([])
    assert result.ranked_findings == []
    assert result.count == 0


def test_severity_ordering_critical_beats_everything():
    rows = [
        _finding_row("ds-low", [_finding("low")]),
        _finding_row("ds-medium", [_finding("medium")]),
        _finding_row("ds-high", [_finding("high")]),
        _finding_row("ds-critical", [_finding("critical")]),
    ]
    result = prioritize_findings(rows)
    assert [f.dataset_id for f in result.ranked_findings] == [
        "ds-critical",
        "ds-high",
        "ds-medium",
        "ds-low",
    ]


def test_confidence_breaks_ties_within_the_same_impact_tier():
    rows = [
        _finding_row("ds1", [_finding("high", confidence=0.5, narrative="low-confidence")]),
        _finding_row("ds2", [_finding("high", confidence=0.9, narrative="high-confidence")]),
    ]
    result = prioritize_findings(rows)
    assert result.ranked_findings[0].narrative == "high-confidence"
    assert result.ranked_findings[1].narrative == "low-confidence"


def test_a_dataset_with_multiple_findings_contributes_multiple_rows():
    rows = [_finding_row("ds1", [_finding("high"), _finding("low")])]
    result = prioritize_findings(rows)
    assert result.count == 2
    assert {f.impact_score for f in result.ranked_findings} == {"high", "low"}


def test_a_dataset_with_no_findings_contributes_no_rows():
    rows = [_finding_row("ds1", [])]
    result = prioritize_findings(rows)
    assert result.ranked_findings == []
    assert result.count == 0


def test_failed_dataset_is_surfaced_not_silently_dropped():
    """Same 'absence of evidence is never evidence of cleanliness' doctrine
    test_executive_priority.py's error tests cover for the claims domain."""
    rows = [_finding_row("ds1", error="LLM timeout")]
    result = prioritize_findings(rows)
    assert result.count == 1
    row = result.ranked_findings[0]
    assert row.impact_score == "medium"
    assert "LLM timeout" in row.narrative
    assert row.business_impact == "data unavailable"


def test_deterministic_tiebreak_by_dataset_id():
    rows = [
        _finding_row("ds-z", [_finding("medium")]),
        _finding_row("ds-a", [_finding("medium")]),
    ]
    result = prioritize_findings(rows)
    assert [f.dataset_id for f in result.ranked_findings] == ["ds-a", "ds-z"]


def test_unknown_impact_score_falls_back_to_low_weight_not_a_crash():
    rows = [_finding_row("ds1", [_finding("nonsense-value", confidence=0.5)])]
    result = prioritize_findings(rows)
    assert result.ranked_findings[0].priority_score == 10.0 + 0.5 * 5  # IMPACT_WEIGHT["low"] fallback
