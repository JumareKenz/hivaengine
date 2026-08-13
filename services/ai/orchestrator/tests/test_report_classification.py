"""
Pure unit tests for app/core/report_classification.py's deterministic (non-LLM) piece —
suggest_metric_value_column. No database, no LLM. Fast, deterministic. The LLM-driven suggestions
in this module (suggest_report_type, suggest_semantic_labels, suggest_dataset_vocabulary's
org_unit_column/metric_name_column) are exercised end to end through real uploads in
tests/test_dataset_vocabulary.py and tests/test_data_uploads.py instead, matching this suite's own
established "real LLM over mocking" convention for classification behavior.
"""

from app.core.report_classification import suggest_metric_value_column


def test_name_hint_match_wins_even_with_other_numeric_columns_present():
    columns = ["metric", "numerator", "denominator", "value"]
    inferred_types = {"metric": "string", "numerator": "float", "denominator": "float", "value": "float"}
    assert suggest_metric_value_column(columns, inferred_types) == "value"


def test_single_remaining_numeric_column_is_accepted_without_a_hint_match():
    columns = ["metric", "score_total"]
    inferred_types = {"metric": "string", "score_total": "float"}
    assert suggest_metric_value_column(columns, inferred_types) == "score_total"


def test_multiple_numeric_columns_with_no_hint_match_is_ambiguous():
    columns = ["metric", "numerator", "denominator"]
    inferred_types = {"metric": "string", "numerator": "float", "denominator": "float"}
    assert suggest_metric_value_column(columns, inferred_types) is None


def test_no_numeric_columns_returns_none():
    columns = ["metric", "department"]
    inferred_types = {"metric": "string", "department": "string"}
    assert suggest_metric_value_column(columns, inferred_types) is None


def test_hint_match_is_case_and_whitespace_insensitive():
    columns = ["metric", "Value"]
    inferred_types = {"metric": "string", "Value": "float"}
    assert suggest_metric_value_column(columns, inferred_types) == "Value"
