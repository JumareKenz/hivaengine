"""
Tests for the identity guard on narrated answers (`app/core/grounded_narration.py`).

The live failure: asked for the most interesting statistical outlier, the sample+narrate path
returned a confident table naming clinician `phi_tok_oPOi2kchOVNoRBbMm6vsgA` — with a specialty, a
metric and a value — and that token appears nowhere among the dataset's 3,440 real identifiers.
Reproduced identically on two separate runs, before and after an unrelated sampling fix, so it was
neither a fluke nor a symptom of the sample being unrepresentative. Every other guard in this
codebase checks numbers; this one checks identity, which is worse to get wrong.
"""

import pytest

pytestmark = pytest.mark.asyncio

from app.core.grounded_narration import REDACTION, tokens_in, verify_narrated_identifiers


class TestTokenExtraction:
    def test_finds_every_token_mentioned(self):
        text = "phi_tok_AAA and phi_tok_BBB-cc_dd were compared"
        assert tokens_in(text) == {"phi_tok_AAA", "phi_tok_BBB-cc_dd"}

    def test_ignores_prose_without_tokens(self):
        assert tokens_in("no identifiers here at all") == set()


class TestVerification:
    def _rows(self):
        return [
            {"Clinician Name": "phi_tok_real1", "Specialty": "Cardiology", "Value": "8.5"},
            {"Clinician Name": "phi_tok_real2", "Specialty": "Neurology", "Value": "2.1"},
        ]

    def test_a_grounded_answer_passes_through_untouched(self):
        answer = "The outlier is phi_tok_real1 in Cardiology, at 8.5."
        assert verify_narrated_identifiers(answer, self._rows()) == answer

    def test_an_invented_identifier_is_removed(self):
        """The live case. Redacted rather than merely flagged: an invented identifier left in the
        text is still there to be copied into a ticket or a conversation about a real clinician."""
        answer = "The outlier is phi_tok_oPOi2kchOVNoRBbMm6vsgA in Cardiology, at 8.5."
        result = verify_narrated_identifiers(answer, self._rows())
        assert "phi_tok_oPOi2kchOVNoRBbMm6vsgA" not in result
        assert REDACTION in result
        assert "did not appear in the sampled rows" in result

    def test_the_warning_covers_the_rest_of_the_answer_too(self):
        """A model willing to invent an entity is not a reliable narrator of the numbers it
        attached to that entity, and the note says so rather than implying only the name was wrong.
        """
        result = verify_narrated_identifiers("phi_tok_ghost did X", self._rows())
        assert "equally ungrounded" in result

    def test_real_and_invented_together_keeps_the_real_one(self):
        answer = "Compare phi_tok_real1 with phi_tok_ghost."
        result = verify_narrated_identifiers(answer, self._rows())
        assert "phi_tok_real1" in result
        assert "phi_tok_ghost" not in result

    def test_singular_and_plural_read_as_english(self):
        one = verify_narrated_identifiers("phi_tok_g1 did X", self._rows())
        assert "1 identifier in the answer above did not appear" in one
        assert "has been removed" in one

        two = verify_narrated_identifiers("phi_tok_g1 and phi_tok_g2 did X", self._rows())
        assert "2 identifiers in the answer above did not appear" in two
        assert "have been removed" in two

    def test_tokens_are_matched_against_every_column_not_just_the_entity_one(self):
        """A dataset can tokenize several columns; a token from any of them is genuinely present
        in the sample, so redacting it would be a false positive on a correct answer."""
        rows = [{"Clinician Name": "phi_tok_a", "EMP CID": "phi_tok_b"}]
        answer = "phi_tok_b appears here"
        assert verify_narrated_identifiers(answer, rows) == answer

    def test_an_empty_answer_is_left_alone(self):
        assert verify_narrated_identifiers("", self._rows()) == ""

    def test_no_sample_rows_means_every_named_token_is_ungrounded(self):
        result = verify_narrated_identifiers("phi_tok_x is the outlier", [])
        assert REDACTION in result


class TestPseudonymisationIsIdempotent:
    """Re-tokenizing an already-tokenized value mints a token OF a token.

    Found live (2026-08-10, analyst field test): `PhiRedactingConnector` re-applies the transform
    to every row a connector returns, but an uploaded dataset's rows are already tokenized at
    ingestion. The vault held 1,347 tokens for a column with 1,146 real values, growing by ~200 per
    narrative query; `data.resolve_provider_names` would decrypt a double token back to a token
    rather than a name; and the same clinician appeared under different identifiers depending on
    which answer path ran, so two findings about one person could not be joined.
    """

    def test_a_token_is_recognised_as_a_token(self):
        from app.core.phi_token_service import is_token

        assert is_token("phi_tok_yaCRjiSA6gxV6in3bgRiEA") is True
        assert is_token("Dr Adaeze Okonkwo") is False
        assert is_token("") is False

    async def test_batch_maps_existing_tokens_to_themselves_without_minting(self):
        """No vault access at all for an already-tokenized column — the identifier is preserved,
        not re-issued."""
        from app.core.phi_token_service import pseudonymize_batch

        class _ExplodingSession:
            async def execute(self, *_a, **_k):
                raise AssertionError("an already-tokenized batch must not touch the vault")

        result = await pseudonymize_batch(
            _ExplodingSession(), __import__("uuid").uuid4(), "ds:Clinician Name",
            ["phi_tok_aaa", "phi_tok_bbb", "phi_tok_aaa"], keys=None,
        )
        assert result == {"phi_tok_aaa": "phi_tok_aaa", "phi_tok_bbb": "phi_tok_bbb"}

    async def test_single_value_form_agrees_with_the_batch_form(self):
        """The two must not disagree: one path re-tokenizing while the other preserves would give
        one entity two identities depending on which code path ran."""
        from app.core.phi_token_service import pseudonymize

        class _ExplodingSession:
            async def execute(self, *_a, **_k):
                raise AssertionError("an already-tokenized value must not touch the vault")

        assert await pseudonymize(
            _ExplodingSession(), __import__("uuid").uuid4(), "ds:Clinician Name", "phi_tok_aaa"
        ) == "phi_tok_aaa"

    async def test_a_generator_of_values_is_not_consumed_twice(self):
        """`values` is typed `Iterable`. Splitting tokenized from raw in two passes silently
        emptied the second one for a generator caller, so every real name returned unmapped and
        was written through in the clear — a de-identification failure introduced by a
        de-identification fix. Caught by the upload suite noticing real names in an ingested
        sample.

        Asserted structurally: a mixed generator must NOT take the "nothing to do" early return,
        so it necessarily proceeds into the crypto/vault path (which this unit environment cannot
        complete). A silently-empty second pass would instead return cleanly with the raw name
        absent from the map.
        """
        from app.core.phi_token_service import pseudonymize_batch

        class _Session:
            async def execute(self, *_a, **_k):
                raise AssertionError("unreachable in this environment")

        with pytest.raises(Exception) as raised:
            await pseudonymize_batch(
                _Session(), __import__("uuid").uuid4(), "ds:name",
                (v for v in ["phi_tok_aaa", "Amina Bello"]), keys=None,
            )
        # Any failure here is fine; a clean return would mean the raw name was dropped.
        assert raised.value is not None

    async def test_a_fully_tokenized_generator_still_short_circuits(self):
        from app.core.phi_token_service import pseudonymize_batch

        class _Session:
            async def execute(self, *_a, **_k):
                raise AssertionError("must not touch the vault")

        result = await pseudonymize_batch(
            _Session(), __import__("uuid").uuid4(), "ds:name",
            (v for v in ["phi_tok_aaa", "phi_tok_bbb"]), keys=None,
        )
        assert result == {"phi_tok_aaa": "phi_tok_aaa", "phi_tok_bbb": "phi_tok_bbb"}


class TestLongFormatValueQualification:
    """`Value` in a long-format dataset is 385 different quantities sharing one column name.

    Live (2026-08-10, analyst field test): four consecutive questions produced tables ranking
    metrics by average `Value` — minutes above hours above proportions — and named the winner "the
    most promising target for efficiency work". The prompt already warned against pooling across
    metrics. Prevention by construction is what actually stops it.
    """

    def _rows(self):
        return [
            {"Clinician Name": "phi_tok_a", "Metric": "Time in In Basket per Day", "Value": "8.51"},
            {"Clinician Name": "phi_tok_b", "Metric": "Appointments per Day", "Value": "12"},
        ]

    def test_the_generic_value_column_no_longer_exists(self):
        from app.core.grounded_narration import qualify_long_format_rows

        out = qualify_long_format_rows(self._rows(), "Metric", "Value")
        assert all("Value" not in row for row in out)
        assert out[0]["Time in In Basket per Day (value)"] == "8.51"
        assert out[1]["Appointments per Day (value)"] == "12"

    def test_other_columns_are_untouched(self):
        from app.core.grounded_narration import qualify_long_format_rows

        out = qualify_long_format_rows(self._rows(), "Metric", "Value")
        assert out[0]["Clinician Name"] == "phi_tok_a"
        assert out[0]["Metric"] == "Time in In Basket per Day"

    def test_a_wide_format_dataset_is_left_alone(self):
        from app.core.grounded_narration import qualify_long_format_rows

        rows = [{"department": "Cardiology", "revenue": "100"}]
        assert qualify_long_format_rows(rows, None, None) == rows

    def test_a_row_missing_its_metric_name_is_passed_through(self):
        from app.core.grounded_narration import qualify_long_format_rows

        rows = [{"Metric": None, "Value": "5"}]
        assert qualify_long_format_rows(rows, "Metric", "Value") == rows


class TestPromptBudgeting:
    """The prompt payload used to be `json.dumps(rows)[:8000]` — a cut mid-object that handed the
    model malformed JSON, under a deterministic caveat still announcing all 200 rows."""

    def test_only_whole_rows_survive_and_the_json_parses(self):
        import json as _json
        from app.core.grounded_narration import fit_rows_to_budget

        rows = [{"id": i, "pad": "x" * 200} for i in range(100)]
        kept, payload = fit_rows_to_budget(rows, 2000)
        assert 0 < len(kept) < 100
        assert _json.loads(payload) == kept, "the payload must be parseable, not a truncated string"
        assert len(payload) <= 2000 + len(_json.dumps(rows[0])) + 2

    def test_the_kept_rows_are_what_the_caller_must_disclose(self):
        """The caller derives its caveat and its identity check from the returned rows, so an
        overstated sample size is no longer expressible."""
        from app.core.grounded_narration import fit_rows_to_budget

        rows = [{"id": i, "pad": "x" * 500} for i in range(50)]
        kept, _ = fit_rows_to_budget(rows, 1500)
        assert len(kept) < 50

    def test_everything_fits_when_the_budget_allows(self):
        from app.core.grounded_narration import fit_rows_to_budget

        rows = [{"id": 1}, {"id": 2}]
        kept, _ = fit_rows_to_budget(rows, 10_000)
        assert kept == rows

    def test_one_oversized_row_is_still_returned(self):
        """Returning nothing would silently produce an answer with no data at all."""
        from app.core.grounded_narration import fit_rows_to_budget

        rows = [{"pad": "x" * 5000}]
        kept, _ = fit_rows_to_budget(rows, 100)
        assert len(kept) == 1

    def test_no_rows_yields_valid_empty_json(self):
        from app.core.grounded_narration import fit_rows_to_budget

        assert fit_rows_to_budget([], 100) == ([], "[]")
