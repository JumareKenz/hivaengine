"""Pure-function unit tests for app/core/phi_transforms.py (ADR-011). No I/O, no database — these
prove the generalization/redaction logic itself is correct in isolation, before any wiring into
PhiRedactingConnector exists."""

from datetime import date, datetime

from app.core.phi_transforms import (
    generalize_age,
    generalize_dob,
    generalize_geography,
    redact_free_text,
)


class TestGeneralizeDob:
    def test_iso_string_returns_year_only(self):
        assert generalize_dob("1990-03-03") == "1990"

    def test_iso_string_with_time_component(self):
        assert generalize_dob("1990-03-03T10:00:00Z") == "1990"

    def test_date_object(self):
        assert generalize_dob(date(1985, 12, 25)) == "1985"

    def test_datetime_object(self):
        assert generalize_dob(datetime(2001, 1, 1, 8, 30)) == "2001"

    def test_leap_year_date(self):
        assert generalize_dob(date(2000, 2, 29)) == "2000"

    def test_none_passthrough(self):
        assert generalize_dob(None) is None

    def test_empty_string(self):
        assert generalize_dob("") == ""

    def test_whitespace_only_string(self):
        assert generalize_dob("   ") == ""

    def test_non_iso_shaped_string_is_redacted_not_guessed(self):
        # "March 3rd, 1990" or "03/03/1990" are not parsed — a wrong guess would silently leak
        # format/content; a fixed placeholder is the safe failure mode.
        assert generalize_dob("March 3rd, 1990") == "[REDACTED_DATE]"
        assert generalize_dob("03/03/1990") == "[REDACTED_DATE]"

    def test_unexpected_type_is_redacted(self):
        assert generalize_dob(12345) == "[REDACTED_DATE]"


class TestGeneralizeAge:
    def test_under_90_passes_through(self):
        assert generalize_age(45) == "45"
        assert generalize_age(0) == "0"
        assert generalize_age(89) == "89"

    def test_over_89_aggregates(self):
        assert generalize_age(90) == "90+"
        assert generalize_age(91) == "90+"
        assert generalize_age(150) == "90+"

    def test_string_input(self):
        assert generalize_age("45") == "45"
        assert generalize_age("95") == "90+"

    def test_none_passthrough(self):
        assert generalize_age(None) is None

    def test_non_numeric_string_is_redacted(self):
        assert generalize_age("elderly") == "[REDACTED_AGE]"

    def test_negative_age_passes_through_unaggregated(self):
        # Not a real age, but not >89 either — the function's contract is purely numeric threshold,
        # not semantic validation of what a sane age is.
        assert generalize_age(-1) == "-1"


class TestGeneralizeGeography:
    def test_multi_component_keeps_coarsest_last_part(self):
        assert (
            generalize_geography("12 Ahmadu Bello Way, Wuse II, Abuja Municipal, FCT") == "FCT"
        )

    def test_two_component(self):
        assert generalize_geography("Ikeja, Lagos") == "Lagos"

    def test_single_component_passes_through_unchanged(self):
        assert generalize_geography("FCT") == "FCT"
        assert generalize_geography("Kaduna") == "Kaduna"

    def test_none_passthrough(self):
        assert generalize_geography(None) is None

    def test_empty_string(self):
        assert generalize_geography("") == ""

    def test_trailing_whitespace_stripped(self):
        assert generalize_geography("Wuse,  FCT  ") == "FCT"


class TestRedactFreeText:
    def test_email_redacted(self):
        result = redact_free_text("Contact patient at amina.bello@example.com for follow-up.")
        assert "[REDACTED_EMAIL]" in result
        assert "amina.bello@example.com" not in result

    def test_nigerian_phone_redacted(self):
        result = redact_free_text("Call 08031234567 to confirm.")
        assert "[REDACTED_PHONE]" in result
        assert "08031234567" not in result

    def test_nin_bvn_redacted(self):
        result = redact_free_text("NIN on file: 12345678901.")
        assert "[REDACTED_NIN_OR_BVN]" in result
        assert "12345678901" not in result

    def test_iso_date_redacted(self):
        result = redact_free_text("Admitted 2024-01-15 with fever.")
        assert "[REDACTED_DATE]" in result
        assert "2024-01-15" not in result

    def test_multiple_matches_in_one_string(self):
        result = redact_free_text("Reach amina@example.com or 08031234567, admitted 2024-01-15.")
        assert result.count("[REDACTED_") == 3

    def test_no_match_passes_through_unchanged(self):
        text = "Patient presented with mild fever and was discharged same day."
        assert redact_free_text(text) == text

    def test_none_returns_empty_string(self):
        assert redact_free_text(None) == ""

    def test_empty_string_returns_empty_string(self):
        assert redact_free_text("") == ""
