from hiva_reporting.csv_renderer import render_csv


def test_renders_header_and_rows_in_column_order():
    csv_bytes = render_csv(["b", "a"], [{"a": 1, "b": 2}, {"a": 3, "b": 4}])
    text = csv_bytes.decode("utf-8")
    lines = text.strip().splitlines()
    assert lines[0] == "b,a"
    assert lines[1] == "2,1"
    assert lines[2] == "4,3"


def test_missing_keys_become_empty_cells():
    csv_bytes = render_csv(["a", "b"], [{"a": 1}])
    text = csv_bytes.decode("utf-8")
    assert text.strip().splitlines()[1] == "1,"


def test_extra_keys_are_ignored():
    csv_bytes = render_csv(["a"], [{"a": 1, "extra": "dropped"}])
    text = csv_bytes.decode("utf-8")
    assert "extra" not in text
    assert "dropped" not in text


def test_empty_data_is_header_only():
    csv_bytes = render_csv(["a", "b"], [])
    assert csv_bytes.decode("utf-8").strip() == "a,b"
