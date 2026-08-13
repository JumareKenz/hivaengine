"""
The reasoning loop, its investigation tools, and what happens when the model misbehaves.

The model is stubbed throughout — deliberately, and not to avoid the cost. Every test here asserts
a property that must hold *regardless of what the model says*, so a stub that says the wrong thing
on purpose is a stronger test than a real call that happens to say the right thing. The cases that
matter are the adversarial ones: a model asserting a scale the data refutes, a model claiming a
denominator nothing measured, a model claiming it ran a tool it never ran. Each of those really
happened during development; each is pinned here.

The end-to-end behaviour against a live model is measured separately, by
`tests/benchmark/semantic_benchmark.py`.
"""

import json
import uuid

import pytest
from sqlalchemy import select

from app.core.database import async_session
from app.core.dataset_queries import list_dataset_columns
from app.core.semantic import memory, probes, reasoner
from app.core.semantic.evidence import (
    _worth_testing_for_a_denominator,
    contradiction_hints_for,
    gather,
    siblings_of,
)
from app.core.semantic.interpretation import (
    SCALE_NORMALIZED_COUNT,
    SCALE_UNIT_INTERVAL,
    ObservedShape,
    Provenance,
    Reading,
    Status,
)
from app.core.semantic.service import metrics_named_in
from app.core.graph_state import UserContext
from app.models.structured_dataset import StructuredDataset
from tests.test_tabular_connector import _upload_and_wait, org_id  # noqa: F401  (fixture reuse)

pytestmark = pytest.mark.asyncio


# --- stub model -------------------------------------------------------------------------------


class StubRouter:
    """Replays scripted responses. `calls` records the prompts, so a test can assert that a second
    round really happened rather than inferring it from the output."""

    model_name = "stub"

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[str] = []

    async def generate(self, prompt, **kwargs):
        self.calls.append(prompt)
        if not self.responses:
            raise AssertionError("the reasoner asked for more turns than the test scripted")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response if isinstance(response, str) else json.dumps(response)


def _conclusion(**reading):
    """A well-formed conclusion with one supporting data item, so status computation has the
    corroboration it needs and each test varies only the thing it is about."""
    return {
        "interpretation": {
            "reading": {"label": "a reading", "concept": "proportion", "unit": "",
                        "scale": "unit_interval", "denominator": None, "confidence": 0.9,
                        "rationale": "because", **reading},
            "supporting": [{"kind": "data", "statement": "values are bounded"}],
            "status": "resolved",
        }
    }


# --- fixtures ---------------------------------------------------------------------------------


async def _upload(org, csv_bytes, name):
    admin = UserContext(user_id="admin-1", tenant_id=org, roles=["org_admin"])
    return await _upload_and_wait(csv_bytes, name, admin)


def _twenty_eighths_csv() -> bytes:
    """Twenty distinct values, every one an exact multiple of 1/28 — the `Days with Appointments`
    shape, reproduced with no healthcare vocabulary anywhere in it."""
    rows = "".join(f"unit-{k},{k / 28:.9f}\n" for k in range(1, 21))
    return ("site,active_span\n" + rows).encode()


async def _load(dataset_id: str):
    async with async_session() as session:
        dataset = await session.get(StructuredDataset, uuid.UUID(dataset_id))
        columns = await list_dataset_columns(session, dataset.dataset_id)
    return dataset, list(columns)


# --- the denominator primitive ----------------------------------------------------------------


class TestFindDenominator:
    """A general arithmetic primitive: it knows nothing about days, clinicians or healthcare, which
    is exactly why it works on data nobody here has seen."""

    def test_it_finds_the_denominator_of_a_normalized_count(self):
        found = probes.find_denominator([k / 28 for k in (1, 3, 9, 15, 22, 7, 11)])
        assert found == (28, 1.0)

    def test_it_returns_the_smallest_satisfying_denominator(self):
        """Every multiple of 1/7 is also a multiple of 1/14 and 1/28, so the largest satisfying N is
        meaningless and only the smallest is the data's real granularity."""
        n, _ = probes.find_denominator([k / 7 for k in (1, 2, 3, 4, 5, 6)])
        assert n == 7

    def test_it_refuses_continuous_data(self):
        assert probes.find_denominator(
            [0.113, 0.7712, 1.9, 3.14159, 2.718, 0.577, 1.618, 0.301, 2.302]
        ) is None

    def test_it_refuses_whole_numbers_because_one_is_not_a_discovery(self):
        assert probes.find_denominator([1.0, 2.0, 3.0, 4.0, 8.0, 13.0, 21.0]) is None

    def test_it_refuses_too_few_distinct_values(self):
        """Four values are all multiples of 1/4 by arithmetic rather than by design; reporting that
        as a finding would be exactly the confident noise this system exists to stop producing."""
        assert probes.find_denominator([0.25, 0.5, 0.75, 1.0]) is None

    def test_it_tolerates_the_rounding_in_stored_decimals(self):
        """Values arrive as text rounded to about nine decimal places, so an exact multiple of 1/28
        never lands exactly on a whole number after scaling."""
        rounded = [float(f"{k / 28:.9f}") for k in range(1, 15)]
        assert probes.find_denominator(rounded) == (28, 1.0)


# --- tension detection ------------------------------------------------------------------------


class TestTensionDetection:
    def test_a_counting_name_over_fractional_data_is_flagged(self):
        hints = contradiction_hints_for(
            "Days with Appointments",
            ObservedShape(count=100, minimum=0.035, maximum=0.785, integral_fraction=0.0, distinct=22),
        )
        assert any("count of whole things" in h for h in hints)

    def test_a_percentage_name_bounded_at_one_is_flagged(self):
        hints = contradiction_hints_for(
            "Percentage of Time in System",
            ObservedShape(count=100, minimum=0.0, maximum=0.98, distinct=90),
        )
        assert any("stored 0–1, not 0–100" in h for h in hints)

    def test_a_counting_name_over_whole_numbers_is_not_flagged(self):
        hints = contradiction_hints_for(
            "Number of Widgets",
            ObservedShape(count=100, minimum=0.0, maximum=94.0, integral_fraction=1.0, distinct=40),
        )
        assert not any("count of whole things" in h for h in hints)

    def test_thin_entity_coverage_is_flagged(self):
        hints = contradiction_hints_for(
            "Some Metric",
            ObservedShape(count=12, minimum=0.0, maximum=3.0, distinct=9, entity_coverage=4),
        )
        assert any("thin evidence" in h for h in hints)

    def test_the_denominator_probe_triggers_on_fractional_data(self):
        assert _worth_testing_for_a_denominator(
            ObservedShape(count=100, integral_fraction=0.0, distinct=22)
        )

    def test_the_denominator_probe_does_not_trigger_on_whole_numbers(self):
        assert not _worth_testing_for_a_denominator(
            ObservedShape(count=100, integral_fraction=1.0, distinct=22)
        )


class TestSiblings:
    def test_related_names_are_ranked_by_shared_words(self):
        found = siblings_of("Time in In Basket per Day", [
            "Time in In Basket per Day - Results", "Appointments per Day", "Pajama Time",
            "Completely Unrelated Widget Score",
        ])
        assert found[0] == "Time in In Basket per Day - Results"
        assert "Completely Unrelated Widget Score" not in found

    def test_the_target_itself_is_never_its_own_sibling(self):
        assert "Pajama Time" not in siblings_of("Pajama Time", ["Pajama Time", "Pajama Time - Night"])


class TestMetricsNamedInAQuestion:
    """Strict on purpose. `select_relevant_metrics` may rank fuzzily because the model then chooses
    from the menu; here a near-miss spends a real model call interpreting the wrong thing."""

    VOCAB = ["Pajama Time", "Time in In Basket per Day", "Days with Appointments"]

    def test_a_verbatim_name_is_matched(self):
        assert metrics_named_in("what is the average Pajama Time?", self.VOCAB) == ["Pajama Time"]

    def test_all_distinctive_words_present_is_matched(self):
        assert "Days with Appointments" in metrics_named_in(
            "how many appointments days are there", self.VOCAB
        )

    def test_partial_overlap_is_rejected(self):
        assert metrics_named_in("show me the time spent", self.VOCAB) == []

    def test_a_question_naming_nothing_returns_nothing(self):
        assert metrics_named_in("what does this dataset contain?", self.VOCAB) == []

    def test_the_number_interpreted_is_capped(self):
        assert len(metrics_named_in("Pajama Time Days with Appointments", self.VOCAB, limit=1)) == 1


class TestResponseParsing:
    def test_a_bare_object_parses(self):
        assert reasoner._parse('{"a": 1}') == {"a": 1}

    def test_a_fenced_object_parses(self):
        assert reasoner._parse('```json\n{"a": 1}\n```') == {"a": 1}

    def test_an_object_wrapped_in_prose_parses(self):
        """A formatting slip must not discard an otherwise good interpretation."""
        assert reasoner._parse('Here you go:\n{"a": 1}\nHope that helps.') == {"a": 1}

    def test_unparseable_output_returns_none_rather_than_raising(self):
        assert reasoner._parse("I'm afraid I can't do that.") is None


# --- the reasoning loop, against a misbehaving model -------------------------------------------


class TestTheReasonerIsRefereed:
    async def test_a_reading_the_data_refutes_is_not_trusted(self, org_id):
        """The load-bearing case. The model asserts, with maximum confidence, a scale the values
        plainly violate; the interpretation must come back unusable."""
        dataset_id = await _upload(org_id, b"site,widgets\na,10\nb,25\nc,43\nd,7\ne,88\nf,12\n", "Referee")
        dataset, columns = await _load(dataset_id)
        router = StubRouter(_conclusion(label="a share", scale="unit_interval", confidence=1.0))

        async with async_session() as session:
            result = await reasoner.interpret(
                session, dataset, "widgets", target_kind="column",
                columns=columns, router=router,
            )

        assert result.status is Status.UNRESOLVED
        assert not result.trusted
        assert "reach 88" in result.contradicts_observation()

    async def test_a_claimed_denominator_with_no_measurement_behind_it_is_rejected(self, org_id):
        """The model really did this: it inferred a denominator by eye from the reported minimum and
        reported it as `test_denominator identified denominator 28`, having run no tool."""
        dataset_id = await _upload(org_id, _twenty_eighths_csv(), "Denominator")
        dataset, columns = await _load(dataset_id)
        router = StubRouter(_conclusion(
            label="a count out of 31", concept="count", scale="normalized_count",
            denominator=31, confidence=0.99,
        ))

        async with async_session() as session:
            result = await reasoner.interpret(
                session, dataset, "active_span", target_kind="column",
                columns=columns, router=router,
            )

        assert result.status is Status.UNRESOLVED
        assert any("measured granularity is 1/28" in e.statement for e in result.contradicting)

    async def test_a_correct_denominator_is_confirmed_by_the_automatic_probe(self, org_id):
        dataset_id = await _upload(org_id, _twenty_eighths_csv(), "Denominator OK")
        dataset, columns = await _load(dataset_id)
        router = StubRouter(_conclusion(
            label="a count out of 28", concept="count", scale="normalized_count",
            denominator=28, confidence=0.95,
        ))

        async with async_session() as session:
            result = await reasoner.interpret(
                session, dataset, "active_span", target_kind="column",
                columns=columns, router=router,
            )

        assert result.trusted
        assert result.reading.denominator == 28
        assert Provenance.INVESTIGATED in result.provenance
        assert result.present(0.75).startswith("0.75")
        assert "21 of 28" in result.present(0.75)

    async def test_the_denominator_probe_runs_before_the_model_is_asked(self, org_id):
        """Pre-emptive, not on request — so the model reasons over a real measurement and cannot be
        the only source of the claim."""
        dataset_id = await _upload(org_id, _twenty_eighths_csv(), "Auto Probe")
        dataset, columns = await _load(dataset_id)
        router = StubRouter(_conclusion(confidence=0.8))

        async with async_session() as session:
            await reasoner.interpret(
                session, dataset, "active_span", target_kind="column",
                columns=columns, router=router,
            )

        assert "INVESTIGATION ALREADY RUN FOR YOU" in router.calls[0]
        assert "multiples of 1/28" in router.calls[0]

    def test_provenance_reflects_what_happened_not_what_the_model_claimed(self):
        """The model claims documentation it was never given.

        Tested against a synthetic bundle rather than a real upload, and that is not a convenience:
        ingestion's `semantic_label` is itself LLM-generated, so "this column has no documentation"
        is not a premise an uploaded CSV can guarantee. A run where ingestion happened to label
        `widgets` as something other than "Widgets" put a genuine documentation item in the bundle
        and the assertion failed on a correct result. The rule is what matters, so the rule is what
        is tested."""
        from app.core.semantic.evidence import EvidenceBundle
        from app.core.semantic.interpretation import EvidenceItem as Item

        bundle = EvidenceBundle(
            dataset_id="d", target="widgets", target_kind="column",
            observed=ObservedShape(count=6, minimum=7.0, maximum=88.0, median=18.5),
            documentation=(),  # nothing documents this field
        )
        claimed = (Item(kind="documentation", statement="the manual says so"),)

        provenance = reasoner._provenance(
            Reading(label="widgets", concept="count", confidence=0.9), bundle, claimed, [],
        )

        assert Provenance.DOCUMENTED not in provenance
        assert Provenance.OBSERVED in provenance

    def test_a_named_unit_with_no_documentation_is_disclosed_as_inferred(self):
        """A distribution can show that values are bounded, granular or non-negative. It can never
        show that they are degrees, minutes or dollars — so a unit with no document behind it came
        from the model's own knowledge, and the sentence must say so.

        Measured: an invented field called `blade_pitch_index` came back "measured in degrees —
        supported by its own distribution and confirmed by investigation". Blade pitch really is
        measured in degrees, so the answer was good and the PROVENANCE was false."""
        from app.core.semantic.evidence import EvidenceBundle

        bundle = EvidenceBundle(
            dataset_id="d", target="blade_pitch_index", target_kind="column",
            observed=ObservedShape(count=120, minimum=4.13, maximum=43.42, median=23.38),
        )
        provenance = reasoner._provenance(
            Reading(label="blade pitch angle", unit="degrees", confidence=0.9),
            bundle, (), [],
        )
        assert Provenance.INFERRED in provenance

    async def test_real_documentation_does_grant_documented_provenance(self, org_id):
        """The other half — without this the rule above could pass by never granting it at all."""
        dataset_id = await _upload(
            org_id, b"site,Pajama Time\na,10\nb,25\nc,43\nd,7\ne,88\nf,12\n", "Documented"
        )
        dataset, columns = await _load(dataset_id)
        router = StubRouter({
            "interpretation": {
                "reading": {"label": "after-hours minutes", "concept": "duration",
                            "scale": "absolute", "confidence": 0.9},
                "supporting": [{"kind": "documentation", "statement": "the catalogue defines it"}],
                "status": "resolved",
            }
        })

        async with async_session() as session:
            result = await reasoner.interpret(
                session, dataset, "Pajama Time", target_kind="column", columns=columns, router=router,
            )

        assert Provenance.DOCUMENTED in result.provenance


class TestInvestigation:
    async def test_a_requested_probe_actually_runs_and_is_recorded(self, org_id):
        dataset_id = await _upload(org_id, _twenty_eighths_csv(), "Investigate")
        dataset, columns = await _load(dataset_id)
        router = StubRouter(
            {"investigate": [{"tool": "histogram", "args": {"bins": 4}}], "why": "shape"},
            _conclusion(confidence=0.85),
        )

        async with async_session() as session:
            result = await reasoner.interpret(
                session, dataset, "active_span", target_kind="column",
                columns=columns, router=router,
            )

        assert len(router.calls) == 2, "the second turn must have happened"
        assert "INVESTIGATION SO FAR" in router.calls[1]
        assert any(t.startswith("histogram") for t in result.investigations)

    async def test_an_unknown_tool_is_reported_rather_than_raised(self, org_id):
        """Asking for something that does not exist is a normal part of investigating; turning it
        into an exception would abort a recoverable interpretation."""
        dataset_id = await _upload(org_id, _twenty_eighths_csv(), "Bad Tool")
        dataset, columns = await _load(dataset_id)
        router = StubRouter(
            {"investigate": [{"tool": "summon_the_answer", "args": {}}]},
            _conclusion(confidence=0.8),
        )

        async with async_session() as session:
            result = await reasoner.interpret(
                session, dataset, "active_span", target_kind="column",
                columns=columns, router=router,
            )

        assert result.reading.label
        assert "no such tool" in router.calls[1]

    async def test_a_probe_against_a_protected_column_discloses_nothing(self, org_id):
        dataset_id = await _upload(
            org_id, b"clinician_name,widgets\nDr Alice,10\nDr Bob,25\nDr Carol,43\n", "Protected"
        )
        dataset, columns = await _load(dataset_id)

        async with async_session() as session:
            result = await probes.breakdown(
                session, dataset, "widgets", "clinician_name",
                target_kind="column", columns=columns,
            )

        assert "Alice" not in result.finding


class TestHonestFailure:
    async def test_an_unavailable_model_degrades_instead_of_raising(self, org_id):
        dataset_id = await _upload(org_id, b"site,widgets\na,10\nb,25\nc,43\n", "Unavailable")
        dataset, columns = await _load(dataset_id)
        router = StubRouter(RuntimeError("provider down"))

        async with async_session() as session:
            result = await reasoner.interpret(
                session, dataset, "widgets", target_kind="column", columns=columns, router=router,
            )

        assert result.reading.label == ""
        assert not result.trusted
        assert result.observed.count == 3, "the observed shape is still real and still useful"

    async def test_unusable_model_output_degrades_instead_of_raising(self, org_id):
        dataset_id = await _upload(org_id, b"site,widgets\na,10\nb,25\nc,43\n", "Garbage")
        dataset, columns = await _load(dataset_id)
        router = StubRouter("I would rather not.")

        async with async_session() as session:
            result = await reasoner.interpret(
                session, dataset, "widgets", target_kind="column", columns=columns, router=router,
            )

        assert not result.trusted
        assert result.statement().startswith("`widgets`: no interpretation was established")

    async def test_a_column_with_no_numbers_never_reaches_the_model(self, org_id):
        dataset_id = await _upload(org_id, b"site,label\na,red\nb,blue\nc,green\n", "No Numbers")
        dataset, columns = await _load(dataset_id)
        router = StubRouter()  # any call at all raises

        async with async_session() as session:
            result = await reasoner.interpret(
                session, dataset, "label", target_kind="column", columns=columns, router=router,
            )

        assert router.calls == []
        assert not result.trusted


class TestSemanticMemory:
    async def test_an_interpretation_survives_a_process_restart(self, org_id):
        """The in-process cache is cleared to simulate a different uvicorn worker — the whole reason
        the table exists rather than a dict."""
        dataset_id = await _upload(org_id, b"site,widgets\na,10\nb,25\nc,43\n", "Memory")
        dataset, columns = await _load(dataset_id)
        router = StubRouter(_conclusion(label="widget tally", concept="count", scale="absolute"))

        async with async_session() as session:
            first = await reasoner.interpret(
                session, dataset, "widgets", target_kind="column", columns=columns, router=router,
            )
            await memory.save(session, first)

        memory.clear_cache()

        async with async_session() as session:
            restored = await memory.load(session, str(dataset.dataset_id), "widgets")

        assert restored is not None
        assert restored.reading.label == "widget tally"

    async def test_a_failed_interpretation_is_not_persisted(self, org_id):
        """A model outage is a fact about the infrastructure, not about the data, and storing it
        would poison the next request into reusing a failure."""
        dataset_id = await _upload(org_id, b"site,widgets\na,10\nb,25\nc,43\n", "No Persist")
        dataset, columns = await _load(dataset_id)
        router = StubRouter(RuntimeError("provider down"))

        async with async_session() as session:
            failed = await reasoner.interpret(
                session, dataset, "widgets", target_kind="column", columns=columns, router=router,
            )
            await memory.save(session, failed)

        memory.clear_cache()
        async with async_session() as session:
            assert await memory.load(session, str(dataset.dataset_id), "widgets") is None

    async def test_a_revision_is_stored_as_a_new_version(self, org_id):
        from app.models.semantic_interpretation import DatasetSemanticInterpretation

        dataset_id = await _upload(org_id, b"site,widgets\na,10\nb,25\nc,43\n", "Versions")
        dataset, columns = await _load(dataset_id)

        async with async_session() as session:
            for label in ("first reading", "second reading"):
                interpretation = await reasoner.interpret(
                    session, dataset, "widgets", target_kind="column", columns=columns,
                    router=StubRouter(_conclusion(label=label, concept="count", scale="absolute")),
                )
                await memory.save(session, interpretation)

            versions = (await session.execute(
                select(DatasetSemanticInterpretation.version)
                .where(DatasetSemanticInterpretation.dataset_id == dataset.dataset_id)
                .order_by(DatasetSemanticInterpretation.version)
            )).scalars().all()

        assert versions == [1, 2], "an earlier belief must remain visible as an earlier belief"
        memory.clear_cache()
        async with async_session() as session:
            assert (await memory.load(session, str(dataset.dataset_id), "widgets")).reading.label \
                == "second reading"
