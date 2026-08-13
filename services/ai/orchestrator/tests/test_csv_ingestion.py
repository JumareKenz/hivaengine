"""Pure-function unit tests for app/core/csv_ingestion.py. No I/O, no database."""

import pytest

from app.core.csv_ingestion import CsvParseError, infer_column_types, parse_csv


class TestParseCsv:
    def test_basic_parse(self):
        raw = b"name,age\nAmina,30\nYusuf,45\n"
        columns, rows = parse_csv(raw)
        assert columns == ["name", "age"]
        assert rows == [{"name": "Amina", "age": "30"}, {"name": "Yusuf", "age": "45"}]

    def test_strips_utf8_bom(self):
        raw = "name,age\nAmina,30\n".encode("utf-8-sig")
        columns, rows = parse_csv(raw)
        assert columns == ["name", "age"]

    def test_empty_values_become_empty_string(self):
        raw = b"name,notes\nAmina,\nYusuf,fine\n"
        _, rows = parse_csv(raw)
        assert rows[0]["notes"] == ""

    def test_no_header_row_raises(self):
        with pytest.raises(CsvParseError):
            parse_csv(b"")

    def test_duplicate_column_names_raise(self):
        with pytest.raises(CsvParseError):
            parse_csv(b"name,name\na,b\n")

    def test_invalid_utf8_raises(self):
        with pytest.raises(CsvParseError):
            parse_csv(b"\xff\xfe\x00\x01")

    def test_whitespace_only_header_raises(self):
        with pytest.raises(CsvParseError):
            parse_csv(b"  , \n")


class TestInferColumnTypes:
    def test_integer_column(self):
        columns, rows = parse_csv(b"age\n30\n45\n60\n")
        assert infer_column_types(columns, rows) == {"age": "integer"}

    def test_float_column(self):
        columns, rows = parse_csv(b"cost\n30.5\n45.25\n")
        assert infer_column_types(columns, rows) == {"cost": "float"}

    def test_date_column(self):
        columns, rows = parse_csv(b"dob\n1990-03-03\n1985-12-25\n")
        assert infer_column_types(columns, rows) == {"dob": "date"}

    def test_boolean_column(self):
        columns, rows = parse_csv(b"active\ntrue\nfalse\nyes\n")
        assert infer_column_types(columns, rows) == {"active": "boolean"}

    def test_mixed_shape_defaults_to_string(self):
        columns, rows = parse_csv(b"mixed\n30\nnot-a-number\n")
        assert infer_column_types(columns, rows) == {"mixed": "string"}

    def test_mixed_integer_and_float_shapes_is_still_float(self):
        """A real, common shape (Epic Signal's long-format Numerator/Denominator/Value columns:
        different metrics in the same column, some integer-valued like "5", some decimal like
        "42.566644") — every value is genuinely numeric, just not uniformly one regex shape. Must
        resolve to "float", not fall through to "string" the way a genuinely non-numeric mix does
        (test_mixed_shape_defaults_to_string above) — first found live, on a real upload, as the
        root cause of a numeric measurement column being needlessly pseudonymized."""
        columns, rows = parse_csv(b"value\n5\n42.566644\n0.161073826\n149\n")
        assert infer_column_types(columns, rows) == {"value": "float"}

    def test_name_column_is_string(self):
        columns, rows = parse_csv(b"name\nAmina\nYusuf\n")
        assert infer_column_types(columns, rows) == {"name": "string"}

    def test_all_empty_column_defaults_to_string(self):
        columns, rows = parse_csv(b"notes\n\n\n")
        assert infer_column_types(columns, rows) == {"notes": "string"}

    def test_sampling_is_bounded(self):
        """Only the first MAX_SAMPLE_ROWS_FOR_TYPE_INFERENCE rows influence inference — a row past
        that bound with a shape-breaking value must not flip the inferred type."""
        from app.core.csv_ingestion import MAX_SAMPLE_ROWS_FOR_TYPE_INFERENCE

        lines = ["age"] + ["30"] * MAX_SAMPLE_ROWS_FOR_TYPE_INFERENCE + ["not-a-number"]
        raw = ("\n".join(lines) + "\n").encode()
        columns, rows = parse_csv(raw)
        assert infer_column_types(columns, rows) == {"age": "integer"}
