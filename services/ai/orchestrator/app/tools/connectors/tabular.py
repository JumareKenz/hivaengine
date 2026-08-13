"""
`TabularConnector` — answers a natural-language question against a Phase B uploaded dataset
(`structured_datasets`/`structured_dataset_rows`). Registered as `data.query_uploads`, kept
separate from `data.query` (universal_sql) rather than federated — merging "your live connected
database" and "a spreadsheet someone uploaded" under one answer raises real correctness questions
(schema drift, no join keys, provenance ambiguity in the narrated answer) nothing in this build's
scope asked to solve; two distinct sources, two distinct capabilities, no silent merging.

Reuses `ConnectorContext.connection_id` to carry a `dataset_id` rather than a `connections.
connection_id` — structurally identical slot (`ConnectorCapability`/`QueryDataTool` already thread
it through unchanged), and `_validate_connection_type`'s own documented contract ("an unknown
connection_id is not rejected here") means an id absent from the `connections` table passes
through untouched, so no changes to either caller were needed to support this reuse.

Wrapped in `PhiRedactingConnector` like every other structured connector (`build_default_
connector_registry()`) even though rows are already de-identified at ingestion time — defense in
depth, catching the case where a classification is later corrected to be more protective and
already-stored rows haven't been re-transformed. `phi_column_classifications` is keyed by real
`connections.connection_id` and never carries a row for a dataset, so the wrapper resolves its
confirmed policy from `structured_dataset_columns` instead when re-checking this connector's output
(`PhiRedactingConnector.query`, `load_dataset_column_policy` in `app/core/phi_policy.py`) — the same
per-column classification `apply_column_transform` used to produce `row_data` in the first place, so
the re-check agrees with the original transform instead of blindly re-guessing it from the column
name alone.

Two-path answer strategy (target architecture reached 2026-08-09, superseding an earlier
ranking-only stopgap): a quantitative question (count/sum/avg/min/max, optionally grouped/
filtered/ranked) is answered by `app/core/tabular_query_engine.py` — real, parameterized SQL/JSONB
aggregation executed by Postgres over the COMPLETE matching row set, real parity with
`UniversalSqlConnector`'s own approach for its own connected databases. A descriptive/narrative
question that isn't shaped like an aggregation (not every question is math) falls through to the
pre-existing sample+narrate path below, unchanged — an LLM reasoning in prose over a bounded
sample, honestly caveated when truncated. `_try_aggregate` decides which path a question needs by
first asking an LLM to propose a structured plan from SCHEMA ONLY (no row data reaches that call),
then validating the plan against this dataset's real columns before trusting any part of it.
"""

import json
import logging
import re
import time
import uuid
from typing import ClassVar

from sqlalchemy import select

from app.core.database import async_session
from app.core.grounded_narration import (
    fit_rows_to_budget,
    qualify_long_format_rows,
    verify_narrated_identifiers,
)
from app.core.dataset_profile import dataset_description, field_payloads, get_profile
from app.core.phi_taxonomy import PhiClassification
from app.core import dataset_sandbox, dataset_session
from app.core.dashboard_analytics import entity_column
from app.core.semantic import annotate, critique_plan, critique_result, understand
from app.core.semantic.service import understand_named
from app.core.dataset_queries import (
    count_distinct_column_values,
    get_tenant_dataset,
    list_distinct_column_values,
    sample_dataset_rows,
    sample_entity_coverage,
)
from app.core.tabular_query_engine import (
    AggregationPlan,
    build_cohort_statement,
    build_context_statement,
    build_relate_statement,
    build_statement,
    entity_column_candidates,
    find_omitted_dimension,
    find_substituted_dimension,
    find_unknown_dimension,
    format_cohort_result,
    format_relate_result,
    format_result,
    MAX_WIDE_COLUMNS,
    MIN_ABS_RHO,
    MIN_PAIRS_FOR_CORRELATION,
    relate_coverage,
    ValidatedRelationship,
    select_relevant_metrics,
    validate_cohort_plan,
    validate_plan,
    validate_relate_plan,
)
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow
from app.providers.task_types import TaskType
from app.tools.connectors.base import ConnectorContext, ConnectorQueryResult, SchemaDescriptor

logger = logging.getLogger("hiva.tools.connectors.tabular")

_PROMPT_ROW_BUDGET = 40_000
"""Character budget for the sampled rows in the narration prompt. Enforced by dropping WHOLE rows
(`fit_rows_to_budget`), never by slicing the serialized JSON — the previous `[:8000]` cut
mid-object, leaving the model to parse a truncated final row.

Raised from 8000 once that truncation was disclosed honestly, which revealed what the old number
had been hiding: on a real wide-column dataset 8000 characters is about THIRTEEN rows, so every
"200-row sample" caveat had been overstating the evidence by more than an order of magnitude. A
sample that thin cannot support a descriptive answer about 1,146 clinicians. 40k keeps the prompt
comfortably bounded while letting the sample actually mean something."""

MAX_ROWS_FOR_LLM_ANSWER = 200
"""Bounds prompt size/cost — uploaded datasets are typically single-spreadsheet-sized, not a live
production table, so this is generous for the intended use case while still being a real ceiling.
Only bounds the sample+narrate fallback path — the aggregation path
(app/core/tabular_query_engine.py) is never subject to this cap; it runs over every row."""

_SAMPLE_CAVEAT_TEMPLATE = (
    "**Note: based on a {sample_size}-row sample, not the full dataset.** This dataset has "
    "{total_rows:,} total rows; the answer below sees {sample_size:,} of them, spread evenly across "
    "the file.{coverage} Counts, \"which X has the most/fewest\", and other whole-dataset claims "
    "may not hold once every row is considered.\n\n"
)
"""Prepended deterministically — never left to the narration LLM's own judgment — whenever
`query()` is answering from a truncated sample. Found live (M&E field-test simulation, 2026-08-09):
the prompt already told the LLM a truncation note ("showing the first N of more rows"), but
compliance was inconsistent — some answers disclosed the sample honestly (a real top-5 request
correctly said a full list "cannot be compiled from this data alone"), others stated a plainly
wrong count as fact ("1 distinct department" against a real 243). A caveat that depends on the LLM
choosing to foreground it, every time, for every phrasing of a count/superlative question, is not
a caveat a caller can rely on — this makes it unconditional and impossible to omit. Superseded for
quantitative questions by the aggregation path below, which needs no sample caveat at all since it
runs over every row — this remains the fallback for whatever the aggregation path can't answer."""


_QUANTITATIVE_MARKERS = re.compile(
    r"\b(how many|how much|count of|number of|total|average|mean|median|sum of|"
    r"highest|lowest|most|least|top \d+|bottom \d+|best|worst|rank(?:ed|ing)?|"
    r"per cent|percent|percentage|spread|deviation|maximum|minimum)\b",
    re.IGNORECASE,
)
"""Deliberately narrow: these mark a question whose answer is a NUMBER computed over the data, and
whose sample-based fallback would therefore be actively wrong rather than merely vaguer. Used only
to decide whether a declined classification is worth one retry (see `_try_aggregate`) — never to
classify a question itself, and never to bypass `validate_plan`."""


def _looks_quantitative(question: str) -> bool:
    return bool(_QUANTITATIVE_MARKERS.search(question))


_CHALLENGE_MARKERS = re.compile(
    r"(could (?:that|it|this) (?:just|simply)? ?be|is (?:that|it|this) just|"
    r"explained by|account(?:s|ed)? for|controlling for|control for|hold(?:ing)? .{0,20}constant|"
    r"still hold|rule (?:that |this )?out|confound|another factor|"
    r"similar amounts? of|comparable |like[- ]for[- ]like)",
    re.IGNORECASE,
)
"""A question that CHALLENGES a relationship rather than asking for one. Answering it with the
same uncontrolled correlation is worse than answering nothing: the analyst asked whether the
finding survives scrutiny and got the finding back, which reads as confirmation. Found live
(2026-08-12) — three consecutive challenges each returned the identical table."""


def _challenges_a_relationship(question: str) -> bool:
    return bool(_CHALLENGE_MARKERS.search(question))


_MEANING_MARKERS = re.compile(
    r"(what does .{1,60} (?:actually )?(?:mean|represent|measure)|"
    r"what is .{1,60} measuring|meaning of|"
    r"is .{1,60} (?:a )?good (?:thing|or)|good thing or a bad thing|"
    r"higher better|is higher (?:good|better|bad|worse)|"
    r"(?:isn't|not) obvious|what (?:do|does) (?:this|that|these|it) (?:field|column|metric|measure)s? )",
    re.IGNORECASE,
)
"""A question about what a metric MEANS, rather than about a number computed from it.

These were routed to the prose-narration sample, which is precisely where a semantic question
cannot be answered honestly: asked whether `delay_minutes_saved` was good or bad, the narrator
answered "because the field is named 'minutes saved', a larger value means more time was saved"
— reasoning from the name, and saying so, while the evidence against it (rho -0.41 against the
outcome) sat in the same conversation. The semantic engine exists to answer exactly this from the
data, and was simply never asked. Found live, 2026-08-12."""


def _asks_what_a_metric_means(question: str) -> bool:
    return bool(_MEANING_MARKERS.search(question))


_COMPUTATION_MARKERS = re.compile(
    r"\b(how many|how much|count|number of|total|sum|average|mean|median|percent|percentage|"
    r"proportion|share|rate|ratio|distribution|spread|deviation|variance|range|"
    r"highest|lowest|most|least|top|bottom|best|worst|rank|compare|comparison|versus|vs\.?|"
    r"more than|less than|greater|fewer|above|below|between|per |breakdown|by group|"
    r"correlat|associat|relationship|related to|driven by|explain)\b",
    re.IGNORECASE,
)
"""A question whose honest answer is a number, a ranking, or a relationship computed over every
row. Broader than `_QUANTITATIVE_MARKERS`, which exists only to decide whether one extra
classification retry is worth paying for; this one decides whether a sample-based answer is
allowed to be returned at all, and the cost of being too narrow here is a fluent wrong number.

Genuinely descriptive questions — "what is this data about", "show me a row", "what does this
field mean" — match none of these and still reach the narrator, which is what it is good at."""


def _needs_real_computation(question: str) -> bool:
    # "What does X mean?" collides with the aggregate "mean". A meaning question has its own path
    # (the semantic engine) and must never be refused as an uncomputable calculation.
    if _asks_what_a_metric_means(question):
        return False
    return bool(_COMPUTATION_MARKERS.search(question)) or _asks_for_a_superlative(question)


MAX_SANDBOX_ATTEMPTS = 4
"""How many times a generated query may be corrected before giving up. A notebook user iterates
until it works; one attempt refused questions that were an obvious fix away. Bounded because each
attempt is a model call and a database round trip."""


_GROUPING_INTENT = re.compile(
    r"\b(?:by|per|for each|across|broken down by|grouped by|split by)\s+(?:the\s+)?"
    r"([a-z_][\w ]{0,40})",
    re.IGNORECASE,
)
"""Grouping INTENT, as opposed to merely naming a column.

The protected-column refusal was firing on any mention of a protected name, so "find the ROUTES
whose on-time rate is below 0.75" — a filter, not a breakdown — was refused with "I can't group by
route_id". Mentioning the entity you are filtering is not asking for a breakdown by it, and
refusing there blocks perfectly answerable questions."""


def _asks_to_group_by(question: str, column: str) -> bool:
    tokens = {t for t in re.split(r"[^a-z0-9]+", column.lower()) if len(t) > 2}
    if not tokens:
        return False
    for phrase in _GROUPING_INTENT.findall(question):
        words = {t for t in re.split(r"[^a-z0-9]+", phrase.lower()) if len(t) > 2}
        if tokens & words:
            return True
    return False


def _attempt_log(attempts: list) -> str:
    """The failed attempts, shown rather than hidden.

    An invisible retry makes a fourth-attempt success look like a first-attempt certainty, and
    hides the most useful signal a reader has about how well the question was understood."""
    if not attempts:
        return ""
    lines = [
        f"{n}. `{reason}`\n   ```sql\n   {sql}\n   ```"
        for n, (sql, reason) in enumerate(attempts, start=1)
    ]
    return (
        f"\n\n<details><summary>{len(attempts)} earlier attempt"
        f"{'s' if len(attempts) > 1 else ''} failed before this one</summary>\n\n"
        + "\n".join(lines)
        + "\n\n</details>"
    )


_SANDBOX_UNAVAILABLE = (
    "**I can't compute that right now.**\n\n"
    "This question needs a calculation that isn't one of my standard query shapes, and the "
    "component that builds those calculations is currently switched off.\n\n"
    "Standard questions — counts, averages, breakdowns by a field, comparisons between groups, "
    "what relates to what — are unaffected and still answer normally."
)
"""Shown when the kill switch is off or the database-level isolation is absent.

Says nothing about which of the two it was, and nothing about SQL, roles, policies or schema: an
operational state is not a thing a user can act on, and naming the missing control tells an
attacker exactly which control to probe for."""


_CANNOT_COMPUTE = (
    "**I can't compute that from this dataset, so I'm not going to guess.**\n\n"
    "This question needs a real calculation over every row, it didn't match any of my standard "
    "query shapes, and {reason}.\n\n"
    "I could describe a sample of the rows instead, but on a dataset this size a sample-based "
    "answer to a quantitative question is a differently-wrong answer, not a vaguer one — so it "
    "would read exactly like a computed answer while not being one.\n\n"
    "Rephrasing usually fixes it. Naming the columns or metrics you mean, and one clear "
    "operation over them (a count, an average, a breakdown by a specific field, a comparison "
    "between two groups), gives me something I can actually run."
)
"""The alternative to a silent fallback. Generalizes the refusal `_asks_for_a_superlative` already
made for ranking questions: a sample cannot answer a whole-dataset question, and an answer that
looks computed but isn't is worse than no answer. Says what failed and what would work, because a
refusal that explains nothing teaches the user nothing about how to get an answer."""


_SUPERLATIVE_MARKERS = re.compile(
    r"\b(highest|lowest|most|least|fewest|greatest|top \d+|bottom \d+|best|worst|"
    r"maximum|minimum|rank(?:ed|ing)?|outlier|strongest|weakest)\b",
    re.IGNORECASE,
)
"""A question whose answer is "which one wins" — the shape a sample fundamentally cannot answer."""


def _asks_for_a_superlative(question: str) -> bool:
    return bool(_SUPERLATIVE_MARKERS.search(question))


_SUPERLATIVE_REFUSAL = (
    "**I can't answer that from a sample, so I'm not going to try.**\n\n"
    "You asked for a ranking. Answering it needs every row: the top value in a {sample_size}-row "
    "sample of {total_rows} is the top value *in that sample*, and nothing makes it the top value "
    "overall.{coverage}\n\n"
    "The full-dataset engine declined this question, so I have no verified ranking to give you. "
    "What usually works instead:\n\n"
    "- Name the metric exactly as the dataset spells it — e.g. \"average **Pajama Time** by "
    "specialty\" rather than \"who is most burnt out\".\n"
    "- Ask for one aggregate at a time (highest / lowest / average / median of a single metric).\n"
    "- Ask what the metrics are first, and I'll list the real ones.\n\n"
    "I can still describe what this sample contains if that's useful — just ask without the "
    "ranking."
)
"""Deterministic, and a refusal rather than a hedge.

Live (2026-08-10/11), every superlative that reached this path produced a confident wrong answer:
"the Rheumatology physician who spends the most time writing notes — 118.9 minutes" (the real
maximum is 179.72, in Family Medicine); a "most interesting statistical outlier" chosen by
comparing metrics measured in different units; four separate rankings of metrics that cannot be
ranked against each other. Each carried an accurate sample caveat directly above it, and the
caveat did not stop the ranking being read as an answer.

A hedged ranking is still a ranking. The only honest output when the question has a determinate
answer the available evidence cannot reach is to say so and point at what would work."""


def _coverage_clause(rows: list[dict], entity: str | None, total_entities: int | None) -> str:
    """" ...covering 37 of 1146 `Clinician Name` values." — the half of the caveat that matters.

    Row count alone understates the problem: "200 of 151,244 rows" reads as a modest limitation,
    while "2 of 1,146 clinicians" tells the reader the answer is about two people. Live, that
    difference was everything — four narrative answers described a single Cardiology physician as
    though describing the health system, and the row-count caveat above them was, literally, true.
    """
    covered = sample_entity_coverage(rows, entity)
    if covered is None or not total_entities:
        return ""
    return f" It covers {covered:,} of {total_entities:,} `{entity}` values."


def _known_semantics_note(dataset: StructuredDataset | None, rows: list[dict]) -> str:
    """Established meanings for the metrics present in a narration sample, from cache only.

    The narrator's standing failure is describing numbers it has no way to understand — it saw
    `Value: 0.79` beside `Metric: Days with Appointments` and had nothing to tell it that 0.79 is
    22 days out of 28. Supplying what is already known costs nothing; deriving what is not would
    turn one model call into six on the cheapest path in the connector."""
    if dataset is None or not dataset.metric_name_column:
        return ""
    from app.core.semantic import memory as semantic_memory

    seen: list[str] = []
    for row in rows:
        name = row.get(dataset.metric_name_column)
        if isinstance(name, str) and name not in seen:
            seen.append(name)
    lines = []
    for name in seen:
        known = semantic_memory.cached(str(dataset.dataset_id), name)
        if known is not None and known.trusted:
            lines.append(f"  - {known.statement()}")
    if not lines:
        return ""
    return (
        "Established meanings for metrics in this data (verified against the dataset's own values "
        "— use them, and do not restate a value in a unit not listed here):\n"
        + "\n".join(lines) + "\n"
    )


def _as_float(value) -> float | None:
    """Postgres returns Decimal for exact aggregates and float for approximate ones; the semantic
    range checks compare against float bounds, so a Decimal that silently failed the comparison
    would disable the check rather than fail it visibly."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _is_groupable(column) -> bool:
    """Mirrors tabular_query_engine._is_group_safe's accepted classifications — kept here only to
    build the prompt's own column lists and the honest "can't group by that" message; the engine's
    own check remains the authority that actually gates a query."""
    return column.classification in ("non_identifying", "provider_identifier")


class TabularConnector:
    connector_type: ClassVar[str] = "tabular"

    @staticmethod
    async def _tenant_dataset(session, ctx: ConnectorContext, dataset_id: uuid.UUID):
        """The dataset, but ONLY if it belongs to the caller's tenant.

        Cross-tenant read, found by probe (2026-08-11): both entry points resolved the dataset with
        a bare `session.get(StructuredDataset, dataset_id)` and never consulted `ctx.tenant_id`, so
        any registered tenant that named another tenant's dataset_id received that dataset's schema
        and an answer computed over its rows. `connection_id` is caller-supplied — it arrives from a
        frontend hint or an LLM's own selection — so it is exactly the field that must never be
        trusted as proof of ownership.

        The blast radius was widened by this file's own value-level profiling: before that, a
        cross-tenant `fetch_schema` disclosed column names and types; afterwards it disclosed the
        real distinct values and numeric statistics, and did so on a path `PhiRedactingConnector`
        does not transform (it rewrites `query` results only). A grounding improvement turned a
        structural leak into a content leak.

        `get_tenant_dataset` returns None both for "no such dataset" and "not yours", so callers
        cannot use the response to probe which dataset ids exist in other tenants — the same
        existence-hiding convention the rest of this service's PHI-adjacent code follows.
        """
        try:
            tenant_uuid = uuid.UUID(ctx.tenant_id)
        except (ValueError, TypeError, AttributeError):
            return None  # no usable tenant identity => no access, never a bare lookup
        return await get_tenant_dataset(session, tenant_uuid, dataset_id)

    async def fetch_schema(self, ctx: ConnectorContext) -> SchemaDescriptor:
        dataset_id = self._parse_dataset_id(ctx.connection_id)
        if dataset_id is None:
            return SchemaDescriptor(connector_type=self.connector_type)

        async with async_session() as session:
            dataset = await self._tenant_dataset(session, ctx, dataset_id)
            if dataset is None:
                return SchemaDescriptor(connector_type=self.connector_type)
            columns = (
                await session.execute(
                    select(StructuredDatasetColumn).where(StructuredDatasetColumn.dataset_id == dataset_id)
                )
            ).scalars().all()

            # Names and types alone describe the shape of the dataset but say nothing about its
            # content, and a caller asked to explain an unseen dataset from shape alone will
            # invent the content. The profile answers "what is actually in here?" from the rows
            # themselves — disclosing values only for columns classified non-identifying.
            profile = await get_profile(session, dataset, list(columns))

        return SchemaDescriptor(
            connector_type=self.connector_type,
            entities=[
                {
                    "name": dataset.display_name,
                    "description": dataset_description(profile, dataset),
                    "fields": field_payloads(profile),
                }
            ],
        )

    async def query(self, natural_language_query: str, ctx: ConnectorContext) -> ConnectorQueryResult:
        started = time.monotonic()
        dataset_id = self._parse_dataset_id(ctx.connection_id)
        if dataset_id is None:
            return ConnectorQueryResult(
                success=False,
                error="No dataset selected — pass the uploaded dataset's id as connection_id.",
                source=self.connector_type,
            )

        async with async_session() as session:
            dataset = await self._tenant_dataset(session, ctx, dataset_id)
            if dataset is None:
                return ConnectorQueryResult(
                    success=False, error=f"Dataset {ctx.connection_id!r} not found.", source=self.connector_type
                )
            columns = (
                await session.execute(
                    select(StructuredDatasetColumn).where(StructuredDatasetColumn.dataset_id == dataset_id)
                )
            ).scalars().all()

        # A question about what a metric MEANS is answered by the semantic engine, which
        # establishes meaning from the dataset's own values, rather than by the prose narrator,
        # which can only read the name. Placed BEFORE `_try_aggregate` because a meaning question
        # is not an aggregation and would otherwise fall straight through to narration.
        if _asks_what_a_metric_means(natural_language_query):
            meaning = await self._explain_metric(
                session_factory=async_session, question=natural_language_query,
                dataset=dataset, columns=columns,
            )
            if meaning is not None:
                return ConnectorQueryResult(
                    success=True, answer=meaning, rows=[], source=self.connector_type,
                    metadata={"dataset_id": str(dataset_id), "path": "semantic"},
                )

        aggregate_answer = await self._try_aggregate(
            session_factory=async_session, question=natural_language_query, dataset=dataset, columns=columns
        )

        # No fixed shape matched. Before the prose narrator ever sees this, try to COMPUTE it with
        # a generated, validated, read-only query — the escape hatch that makes the fixed
        # vocabulary a fast path rather than a ceiling.
        if aggregate_answer is None and _needs_real_computation(natural_language_query):
            aggregate_answer = await self._try_sandbox(
                session_factory=async_session, question=natural_language_query,
                dataset=dataset, columns=columns, session_key=ctx.session_key,
            )
            if aggregate_answer is None:
                aggregate_answer = _CANNOT_COMPUTE.format(
                    reason="I couldn't generate a query for it either"
                )
        if aggregate_answer is not None:
            return ConnectorQueryResult(
                success=True,
                answer=aggregate_answer,
                # Deliberately empty — and the reason is NOT payload size, which is what the
                # original 92.6 MB incident was about. Returning the (≤50-row, already PHI-safe)
                # grouped result here would make this capability composable: a plan chaining
                # data.query_uploads -> data.resolve_provider_names currently has nothing
                # machine-readable to pass along, so "who are the top 3 by Pajama Time, and what
                # are their names?" is unanswerable however the plan is written.
                #
                # It cannot be done until `PhiRedactingConnector._scrub_narrative` stops rewriting
                # this answer. That method blind-`str.replace`es every raw->token substitution it
                # derives from `data` into `answer`, so emitting rows containing a group size of
                # `1` rewrote every "1" in the prose and turned a verified deterministic answer
                # into "aA53.429" (caught by this module's own group-size test). Composability is
                # worth having; corrupting the one output whose every number is computed rather
                # than narrated is not the way to buy it.
                data=[],
                row_count=dataset.row_count or 0,
                query_used=f"tabular dataset={dataset.display_name!r} aggregation question={natural_language_query!r}",
                confidence=0.95,
                execution_ms=int((time.monotonic() - started) * 1000),
                source=self.connector_type,
            )

        # Spread across the whole dataset, not its opening — a long-format export is written
        # entity by entity, so "the first 200 rows" is a handful of entities, never a sample.
        # Also stops loading 151k ORM rows in order to use 200 of them.
        entity = entity_column(list(columns))
        async with async_session() as session:
            bounded, total_rows = await sample_dataset_rows(
                session, dataset_id, MAX_ROWS_FOR_LLM_ANSWER
            )
            total_entities = (
                await count_distinct_column_values(session, dataset_id, entity) if entity else None
            )

        truncated = total_rows > len(bounded)

        # A ranking question has one correct answer and a sample cannot reach it. Refusing beats
        # narrating: every superlative that reached this path produced a confident wrong winner,
        # under an accurate caveat that did not stop it being read as the answer.
        if truncated and _asks_for_a_superlative(natural_language_query):
            entity = entity_column(list(columns))
            logger.info("Refusing a superlative on the sample path: %r", natural_language_query)
            async with async_session() as session:
                total_entities = (
                    await count_distinct_column_values(session, dataset_id, entity) if entity else None
                )
            return ConnectorQueryResult(
                success=True,
                answer=_SUPERLATIVE_REFUSAL.format(
                    sample_size=f"{len(bounded):,}",
                    total_rows=f"{total_rows:,}",
                    coverage=_coverage_clause(bounded, entity, total_entities),
                ),
                data=[],
                row_count=total_rows,
                query_used=f"tabular dataset={dataset.display_name!r} declined-superlative={natural_language_query!r}",
                confidence=1.0,
                execution_ms=int((time.monotonic() - started) * 1000),
                source=self.connector_type,
            )

        answer, narrated_rows = await self._answer(
            natural_language_query, dataset.display_name, bounded, truncated, dataset=dataset
        )
        # The narration LLM writes free text over these rows; nothing in the prompt can stop it
        # naming an entity that was never there, and live it did exactly that — twice, for the
        # same question. Checked in code against the rows it was actually shown.
        answer = verify_narrated_identifiers(answer, narrated_rows)
        if truncated:
            answer = _SAMPLE_CAVEAT_TEMPLATE.format(
                sample_size=len(narrated_rows),
                total_rows=total_rows,
                coverage=_coverage_clause(narrated_rows, entity, total_entities),
            ) + answer

        return ConnectorQueryResult(
            success=True,
            answer=answer,
            # `bounded`, not `row_dicts` — real bug found live (2026-08-09): this used to return
            # the ENTIRE dataset here regardless of size, which capability_agent.py's
            # table_artifact() then ships to the client as ONE table artifact over SSE with no cap
            # at all. Measured directly against a real 151,244-row dataset: a single artifact_update
            # event came to 92.6 MB — no real browser can receive and render that, and it's the
            # likely actual cause of what looked like a blank/hung chat response, not a genuinely
            # empty model completion. `data` now matches exactly the rows `_answer()` actually
            # reasoned over — the table a user sees can never disagree with the prose describing
            # it, which the old unbounded behavior didn't guarantee either. `row_count` stays the
            # TRUE total (unaffected) — that's what the sample-caveat disclosure above needs.
            data=bounded,
            row_count=total_rows,
            query_used=f"tabular dataset={dataset.display_name!r} question={natural_language_query!r}",
            confidence=0.7,
            execution_ms=int((time.monotonic() - started) * 1000),
            source=self.connector_type,
        )

    async def _try_sandbox(
        self, *, session_factory, question: str, dataset: StructuredDataset, columns,
        session_key: str | None = None,
    ) -> str | None:
        """A generated, validated, read-only SQL query for a question no fixed shape expressed.

        Iterates like a notebook: up to MAX_SANDBOX_ATTEMPTS tries, each failure fed back with the
        database's own error, and every attempt SHOWN in the answer. Invisible retries would make
        a fourth-attempt success look like a first-attempt certainty."""
        safe = dataset_sandbox.safe_columns(list(columns), dataset)
        if not safe:
            return None

        # Two gates before any query is generated, both fail-closed on the security side.
        async with session_factory() as probe:
            enabled, why = await dataset_sandbox.sandbox_enabled(probe)
            if not enabled:
                logger.warning("Sandbox disabled by kill switch: %s", why)
                await dataset_sandbox.record_execution(
                    probe, tenant_id=dataset.tenant_id, session_key=session_key,
                    dataset_id=dataset.dataset_id, statement="", outcome="disabled",
                    reason=why, isolation="n/a",
                )
                return _SANDBOX_UNAVAILABLE
            isolated, detail = await dataset_sandbox.isolation_status(probe)
            if not isolated:
                # Refusing beats running generated SQL with the application's own privileges.
                logger.error("Sandbox isolation is not installed (%s) — refusing to run.", detail)
                await dataset_sandbox.record_execution(
                    probe, tenant_id=dataset.tenant_id, session_key=session_key,
                    dataset_id=dataset.dataset_id, statement="", outcome="not_isolated",
                    reason=detail, isolation="missing",
                )
                return _SANDBOX_UNAVAILABLE

        safe_names = {c.column_name for c in safe}
        protected = [c for c in columns if c.column_name not in safe_names]
        named = find_substituted_dimension(question, None, list(protected), exclude=set())
        if named and _asks_to_group_by(question, named):
            column = next(c for c in columns if c.column_name == named)
            logger.info("Sandbox declined: question named protected column %r.", named)
            return self._protected_dimension_message(named, column, columns)

        variables = []
        if session_key:
            async with session_factory() as session:
                variables = await dataset_session.load(session, session_key, dataset.dataset_id)

        prompt = self._sandbox_prompt(question, safe, variables)
        # EVERY real column name, not just the protected ones. Found live (2026-08-13): asked for
        # four equal bands by firmware age, the model wrote
        # `ntile(4) OVER (...) AS "scanner_firmware_age_days"` — a header naming a column whose
        # values it does not contain, and which Postgres then resolved back to the original column
        # in the GROUP BY, returning 180 rows instead of 4. A result column labelled with a raw
        # column's name is a mislabelling whether or not that column is sensitive.
        forbidden = {c.column_name for c in columns}
        relations = {v.name for v in variables}
        extra_ctes = dataset_session.as_ctes(variables)

        attempts: list[tuple[str, str]] = []
        attempt_prompt = prompt
        for _ in range(MAX_SANDBOX_ATTEMPTS):
            proposal = await self._generate_sql(attempt_prompt)
            if proposal is None:
                return None
            statement, save_as, note = proposal

            try:
                async with session_factory() as session:
                    headers, rows = await dataset_sandbox.run(
                        session, dataset.dataset_id, safe, statement,
                        forbidden_aliases=forbidden, extra_ctes=extra_ctes,
                        extra_relations=relations,
                    )
            except dataset_sandbox.SandboxRejection as rejection:
                # Never retried. A rejected query asked for something out of scope, and re-asking
                # invites a phrasing that slips past the guard rather than a correct query.
                logger.info("Sandbox rejected a generated query: %s", rejection)
                async with session_factory() as audit:
                    await dataset_sandbox.record_execution(
                        audit, tenant_id=dataset.tenant_id, session_key=session_key,
                        dataset_id=dataset.dataset_id, statement=statement,
                        outcome="rejected", reason=str(rejection),
                    )
                return _CANNOT_COMPUTE.format(
                    reason=dataset_sandbox.public_reason(str(rejection))
                ) + _attempt_log(attempts)
            except Exception as exc:  # noqa: BLE001 — a broken query is a refusal, never a fallback
                reason = dataset_sandbox.summarize_error(exc)
                logger.warning("Sandbox attempt failed (%s)", reason)
                async with session_factory() as audit:
                    await dataset_sandbox.record_execution(
                        audit, tenant_id=dataset.tenant_id, session_key=session_key,
                        dataset_id=dataset.dataset_id, statement=statement,
                        outcome="failed", reason=reason,
                    )
                attempts.append((statement, dataset_sandbox.public_reason(reason)))
                attempt_prompt = (
                    f"{prompt}\n\nYour previous attempt was:\n{statement}\n\n"
                    f"It failed with: {reason}\nWrite a corrected query. Same rules."
                )
                continue

            async with session_factory() as audit:
                await dataset_sandbox.record_execution(
                    audit, tenant_id=dataset.tenant_id, session_key=session_key,
                    dataset_id=dataset.dataset_id, statement=statement, outcome="succeeded",
                    rows_returned=len(rows),
                )

            saved = ""
            if save_as and session_key:
                saved = await self._save_variable(
                    session_factory, dataset, session_key, save_as, statement, note,
                    reserved=safe_names | relations,
                )

            return (
                dataset_sandbox.format_result(
                    question,
                    dataset_sandbox.validate(
                        statement, forbidden_aliases=forbidden, extra_relations=relations
                    ),
                    headers, rows,
                )
                + saved
                + _attempt_log(attempts)
            )

        return _CANNOT_COMPUTE.format(
            reason=f"after {MAX_SANDBOX_ATTEMPTS} attempts, {attempts[-1][1]}"
        ) + _attempt_log(attempts)

    @staticmethod
    def _sandbox_prompt(question: str, safe, variables) -> str:
        saved = dataset_session.describe(variables)
        return (
            "Write ONE PostgreSQL SELECT statement that answers the question below.\n\n"
            f"You are querying a table called `{dataset_sandbox.SCOPE_RELATION}`, one row per "
            f"record, with these columns:\n{dataset_sandbox.column_menu(safe)}\n\n"
            + (saved + "\n\n" if saved else "")
            + "RULES — a query that breaks any of them is rejected outright:\n"
            f"  * Read ONLY from `{dataset_sandbox.SCOPE_RELATION}`"
            + (f" or {', '.join('`' + v.name + '`' for v in variables)}" if variables else "")
            + ". No other table exists.\n"
            "  * Start with SELECT. No WITH, no semicolons, no comments, no INTO.\n"
            "  * Quote column names with double quotes exactly as spelled above.\n"
            "  * Numeric columns are already cast to double precision; a non-numeric value is "
            "NULL, so use them directly in aggregates.\n"
            "  * Never label a result column with the name of ANY column in the table — a "
            "computed value needs its own new name (`firmware_band`, not `scanner_firmware_age_days`).\n"
            "  * Return a small, readable result — aggregate rather than listing raw rows.\n\n"
            "FITTING A MODEL is ordinary SQL here. `regr_slope(y, x)`, `regr_intercept(y, x)` and "
            "`regr_r2(y, x)` fit and score a least-squares line; `corr(y, x)` gives the "
            "correlation; `ntile(n) OVER (ORDER BY col)` segments into equal groups; "
            "`width_bucket` builds a histogram; `percentile_cont` gives any quantile. Use them "
            "rather than approximating.\n\n"
            "Two columns — one label, one number — render as a chart automatically, so prefer "
            "that shape when the answer is a comparison.\n\n"
            'Respond with ONLY a JSON object: {"sql": "<the SELECT>", "save_as": "<a short '
            'lowercase name to remember this result by, or null>", "note": "<one short phrase '
            'describing what it is>"}\n'
            "Set save_as when the result is something the user is likely to refer back to (a "
            "cohort, a filtered subset, a per-group summary). Otherwise null.\n\n"
            f"Question: {question}"
        )

    @staticmethod
    async def _generate_sql(prompt: str):
        """Returns (sql, save_as, note) or None when the model is unavailable or silent."""
        try:
            from app.providers.model_router import get_model_router

            raw = await get_model_router().generate(prompt, task=TaskType.REASONING, temperature=0.0)
        except Exception as exc:  # noqa: BLE001 — an unavailable model is not a refusal
            logger.warning("Sandbox SQL generation failed (%r)", exc)
            return None
        if not raw or not raw.strip():
            return None

        body = raw.strip()
        if body.startswith("```"):
            body = re.sub(r"^```[a-zA-Z]*\n?|```$", "", body).strip()

        # Tolerant: a model told to emit JSON sometimes emits the SQL alone, and that is still a
        # usable answer — it simply names nothing.
        try:
            start = body.index("{")
            parsed = json.loads(body[start: body.rindex("}") + 1])
            return (
                str(parsed.get("sql") or "").strip(),
                (parsed.get("save_as") or None),
                str(parsed.get("note") or "").strip(),
            )
        except (ValueError, json.JSONDecodeError):
            return body, None, ""

    @staticmethod
    async def _save_variable(session_factory, dataset, session_key, save_as, statement, note, *, reserved):
        name = dataset_session.usable_name(str(save_as), reserved)
        if not name:
            return ""
        async with session_factory() as session:
            existing = await dataset_session.load(session, session_key, dataset.dataset_id)
            if len(existing) >= dataset_session.MAX_VARIABLES and name not in {v.name for v in existing}:
                return (
                    f"\n\n_Not saved as `{name}` — this dataset already has "
                    f"{dataset_session.MAX_VARIABLES} saved results. Ask me to forget one first._"
                )
            await dataset_session.save(
                session, session_key=session_key, tenant_id=dataset.tenant_id,
                dataset_id=dataset.dataset_id, name=name, sql=statement, description=note,
            )
        return f"\n\n_Saved as `{name}` — refer to it by name in a later question._"

    @staticmethod
    def _protected_dimension_message(requested: str, column, columns) -> str:
        """One wording for "that column is protected", wherever the refusal originates."""
        usable = [c.column_name for c in columns if _is_groupable(c)]
        return (
            f"I can't group by **{requested}** on this dataset — it's stored as protected "
            f"(`{column.classification}` / `{column.transform_strategy}`), so its values "
            "are de-identified tokens rather than real labels, and grouping by them would "
            "produce rows nobody can interpret.\n\n"
            f"Dimensions available for grouping here: {', '.join(f'`{u}`' for u in usable)}.\n\n"
            "Ask again naming one of those, or have an admin reclassify "
            f"`{requested}` as non-identifying if it genuinely isn't sensitive."
        )

    async def _explain_metric(self, *, session_factory, question, dataset, columns) -> str | None:
        """What a named metric actually is, established from this dataset's own values.

        Returns None whenever the question does not resolve to exactly the metrics this dataset
        has, so the caller falls through unchanged — a meaning question about something that
        isn't a metric here is still a question the narrator may be able to answer."""
        is_long = bool(dataset.metric_name_column and dataset.metric_value_column)
        vocabulary: list[str]
        if is_long:
            async with session_factory() as session:
                names, _ = await list_distinct_column_values(
                    session, dataset.dataset_id, dataset.metric_name_column
                )
            vocabulary = list(names or [])
        else:
            vocabulary = [
                c.column_name for c in columns
                if c.inferred_type in ("integer", "float") and _is_groupable(c)
            ]
        if not vocabulary:
            return None

        async with session_factory() as session:
            entity = entity_column(list(columns))
            context = await self._context_line(session, dataset, columns)
            interpretations = await understand_named(
                session, dataset, question, vocabulary,
                columns=list(columns), entity_column=entity, dataset_context=context,
            )
        established = [i for i in interpretations.values() if i.reading.label]
        if not established:
            return None

        blocks = []
        for interpretation in established:
            blocks.append(interpretation.statement())
            # A direction claim ("higher is better") is the one thing a NAME most often gets
            # wrong, so where the dataset can speak to it, it does — see `_direction_evidence`.
            evidence = await self._direction_evidence(
                session_factory, dataset, columns, interpretation.target, vocabulary,
            )
            if evidence:
                blocks.append(evidence)
        return "\n\n".join(blocks)

    async def _direction_evidence(
        self, session_factory, dataset, columns, metric: str, vocabulary: list[str]
    ) -> str:
        """How this metric moves against everything else — the evidence a name cannot provide.

        `delay_minutes_saved` reads like a benefit and behaves like a cost; nothing but its
        relationship to the rest of the dataset can settle that, and stating the strongest few
        associations lets the reader settle it themselves rather than trusting either the name or
        an assertion about it."""
        is_long = bool(dataset.metric_name_column and dataset.metric_value_column)
        if is_long:
            entity = await self._resolve_entity_column(session_factory, dataset, columns)
            if not entity:
                return ""
            query = ValidatedRelationship(
                target_metric=metric, entity_column=entity,
                metric_name_column=dataset.metric_name_column,
                metric_value_column=dataset.metric_value_column,
            )
        else:
            others = [c for c in vocabulary if c != metric][:MAX_WIDE_COLUMNS]
            if not others:
                return ""
            query = ValidatedRelationship(
                target_metric=metric, entity_column="", metric_name_column="",
                metric_value_column="", wide_columns=others,
            )
        try:
            async with session_factory() as session:
                rows = (await session.execute(
                    build_relate_statement(query, dataset.dataset_id)
                )).all()
        except Exception as exc:  # noqa: BLE001 — meaning is still worth returning without this
            logger.warning("Direction evidence failed for %r (%r)", metric, exc)
            return ""

        strongest = sorted(
            ((abs(float(r)), float(r), m) for m, r, _ in rows if r is not None and abs(float(r)) >= MIN_ABS_RHO),
            reverse=True,
        )[:5]
        if not strongest:
            return ""
        lines = [f"  - {m} — rho {rho:+.2f}" for _, rho, m in strongest]
        return (
            f"**How `{metric}` actually behaves in this dataset** (rank correlation with the "
            f"metrics it moves with most strongly — read the signs to see whether a high value "
            f"travels with good outcomes or bad ones):\n" + "\n".join(lines)
        )

    @staticmethod
    async def _resolve_entity_column(session_factory, dataset, columns) -> str | None:
        """The most fine-grained safe column — what a per-entity correlation must be computed per.

        A provider identifier wins outright when the dataset has one (it IS the entity by
        definition). Otherwise the highest distinct count wins: correlating a 40-clinician dataset
        per-department would compute a real coefficient over a handful of points and present it
        with the same confidence as one over forty."""
        candidates = entity_column_candidates(columns, dataset)
        if not candidates:
            return None
        identifiers = {
            c.column_name for c in columns
            if c.classification == PhiClassification.PROVIDER_IDENTIFIER.value
        }
        best, best_n, best_real = None, -1, 0
        async with session_factory() as session:
            for name in candidates:
                real = await count_distinct_column_values(session, dataset.dataset_id, name)
                n = real + (10**9 if name in identifiers else 0)
                if n > best_n:
                    best, best_n, best_real = name, n, real
        if best_real < MIN_PAIRS_FOR_CORRELATION:
            # Nothing here is fine-grained enough to correlate PER. Falling through beats
            # computing a real coefficient over a handful of points and presenting it with the
            # same confidence as one over a thousand. Reached when a dataset's true entity column
            # is protected (an unrecognised identifier takes the fail-closed pseudonymize default
            # and is therefore not group-safe), leaving only the coarse grouping columns.
            logger.info(
                "No column fine-grained enough to correlate per (best %r has %d distinct values).",
                best, best_real,
            )
            return None
        return best

    async def _try_aggregate(
        self, *, session_factory, question: str, dataset: StructuredDataset, columns: list[StructuredDatasetColumn]
    ) -> str | None:
        """Returns a real, computed aggregation answer (over EVERY matching row, not a sample), or
        None to fall through to the existing sample+narrate path — never raises, never claims an
        aggregation that wasn't actually validated against this dataset's real columns."""
        is_long_format = bool(dataset.metric_name_column and dataset.metric_value_column)
        known_metric_names: list[str] | None = None
        if is_long_format:
            async with session_factory() as session:
                known_metric_names, _ = await list_distinct_column_values(
                    session, dataset.dataset_id, dataset.metric_name_column
                )
            if not known_metric_names:
                return None  # nothing safe to aggregate — skip the LLM call entirely

        # SEMANTIC UNDERSTANDING BEFORE PLANNING. Only for metrics the question actually NAMES
        # (`metrics_named_in` demands a verbatim or all-tokens match, not fuzzy overlap), capped at
        # three, and served from memory after the first time. So the common question — one that
        # names no metric, or names one already interpreted — adds no model call at all, while the
        # case that needs it gets a planner that knows the difference between a metric stored 0–1
        # and one stored 0–100 before it decides what to compute.
        preplan = await self._preplan_semantics(
            session_factory, question=question, dataset=dataset, columns=columns,
            known_metric_names=known_metric_names,
        )

        plan = await self._classify_aggregation(
            question, dataset=dataset, columns=columns, known_metric_names=known_metric_names,
            semantics=preplan,
        )
        if not plan.can_answer and _looks_quantitative(question):
            # Real reliability defect found live (2026-08-10, analyst field test): this single
            # classification call is NOT deterministic even at temperature=0.0 — the identical
            # count question routed to real SQL on two runs and fell back to the 200-row sample on
            # a third. For a quantitative question that fallback isn't merely lower quality, it's
            # a differently-WRONG answer ("1 distinct department" against a true 243), so the same
            # analyst asking the same question twice could get a real number or a fabricated one.
            # Retrying once, and only when the question carries unambiguous quantitative markers,
            # bounds the extra cost to exactly the disagreement case (a prose question matches no
            # marker and never retries) while removing the coin-flip on the answers where being
            # wrong matters most. Still only an ATTEMPT — validate_plan remains the authority.
            logger.info("Classifier declined a quantitative-looking question; retrying once: %r", question)
            plan = await self._classify_aggregation(
                question, dataset=dataset, columns=columns, known_metric_names=known_metric_names,
                semantics=preplan,
            )

        if plan.kind == "cohort_compare":
            cohort = validate_cohort_plan(plan, dataset, columns, known_metric_names=known_metric_names)
            if cohort is None:
                if plan.can_answer:
                    logger.info("Cohort plan failed validation against real columns — falling through: %r", plan)
                return None
            async with session_factory() as session:
                rows = (await session.execute(build_cohort_statement(cohort, dataset.dataset_id))).all()
            return format_cohort_result(cohort, rows)

        if plan.kind == "relate" and not plan.control_metric and _challenges_a_relationship(question):
            # The classifier chose the right SHAPE but not the control, and returning the
            # uncontrolled relationship to someone challenging it is the failure this whole
            # branch exists to prevent. One retry, only for questions carrying an unambiguous
            # challenge marker — the same bounded-retry discipline `_looks_quantitative` uses.
            logger.info("Challenge question planned without a control; retrying once: %r", question)
            retried = await self._classify_aggregation(
                question, dataset=dataset, columns=columns, known_metric_names=known_metric_names,
                semantics=preplan,
            )
            if retried.kind == "relate" and retried.control_metric:
                plan = retried

        if plan.kind == "relate":
            is_long = bool(dataset.metric_name_column and dataset.metric_value_column)
            if is_long and not plan.cohort_entity_column:
                # Resolved from the data, not asked of the model: the entity is the finest-grained
                # safe column, and only the database knows which that is.
                resolved = await self._resolve_entity_column(session_factory, dataset, columns)
                if resolved:
                    plan = plan.model_copy(update={"cohort_entity_column": resolved})
            related = validate_relate_plan(plan, dataset, columns, known_metric_names=known_metric_names)
            if related is None:
                if plan.can_answer:
                    logger.info("Relate plan failed validation against real columns — falling through: %r", plan)
                return None
            async with session_factory() as session:
                rows = (await session.execute(build_relate_statement(related, dataset.dataset_id))).all()
                # Coverage is not a detail here. A correlation set for a metric two-thirds of the
                # population reports describes that two-thirds, and the analyst must be told so
                # before they act on it — see `LOW_COVERAGE_SHARE`.
                target_n, total_n = await relate_coverage(
                    session, dataset, related.entity_column, related.target_metric
                )
            return format_relate_result(
                related, rows, target_entities=target_n, total_entities=total_n
            )

        # Deterministic semantic check BEFORE the schema check: the LLM may not have flagged the
        # substitution itself (it didn't, live), so the code confirms independently that the plan
        # answers the dimension the question actually named.
        # Everything the question might name for a non-grouping reason: the metric being
        # aggregated, plus a long-format dataset's own metric-name/value carrier columns.
        not_dimensions = {c for c in (plan.metric, dataset.metric_name_column,
                                      dataset.metric_value_column) if c}
        substituted = find_substituted_dimension(
            question, plan.group_by, columns, exclude=not_dimensions
        )
        if substituted and not plan.unavailable_dimension:
            named = next(c for c in columns if c.column_name == substituted)
            if _is_groupable(named):
                # The question's own dimension is available and safe — the plan simply picked the
                # wrong one. Correct it rather than refusing: the analyst asked a perfectly
                # answerable question and deserves the answer, not an explanation.
                logger.info(
                    "Plan grouped by %r but the question named the available column %r — correcting.",
                    plan.group_by, substituted,
                )
                plan = plan.model_copy(update={"group_by": substituted})
            elif _asks_to_group_by(question, substituted):
                logger.info(
                    "Plan grouped by %r but the question named protected column %r — disclosing.",
                    plan.group_by, substituted,
                )
                plan = plan.model_copy(update={"unavailable_dimension": substituted})
            else:
                # The question NAMED a protected column without asking to break results down by
                # it — "find the routes whose on-time rate is below 0.75" mentions the entity it
                # filters, and refusing there blocks a perfectly answerable question with an
                # explanation about grouping the user never asked for. Found live, 2026-08-13.
                logger.info(
                    "Question mentions protected column %r but asks no breakdown by it — continuing.",
                    substituted,
                )

        # Gated on grouping INTENT wherever the flag came from — the deterministic check above or
        # the classifier itself. A question that merely names a protected entity while filtering on
        # it ("find the routes whose on-time rate is below 0.75") must not be answered with an
        # explanation about grouping nobody asked for. Found live, 2026-08-13.
        if plan.unavailable_dimension and not _asks_to_group_by(question, plan.unavailable_dimension):
            logger.info(
                "Ignoring unavailable_dimension %r — the question asks no breakdown by it.",
                plan.unavailable_dimension,
            )
            plan = plan.model_copy(update={"unavailable_dimension": None})

        if plan.unavailable_dimension:
            # Real correctness/trust defect found live (2026-08-10, analyst field test): asked
            # "which SPECIALTY has the highest average Time Outside Scheduled Hours", the answer
            # came back grouped by `Department` — a different dimension entirely — with nothing
            # saying so. Specialty is pseudonymized on that dataset and therefore absent from the
            # groupable list, so the classifier quietly substituted the nearest available column.
            # Silently answering a DIFFERENT question than the one asked is worse than refusing:
            # the analyst has no way to know the finding isn't about specialties at all.
            requested = plan.unavailable_dimension
            column = next((c for c in columns if c.column_name == requested), None)
            if column is not None:
                usable = [c.column_name for c in columns if _is_groupable(c)]
                logger.info("Question asked to group by non-groupable column %r — answering honestly.", requested)
                return (
                    f"I can't group by **{requested}** on this dataset — it's stored as protected "
                    f"(`{column.classification}` / `{column.transform_strategy}`), so its values "
                    "are de-identified tokens rather than real labels, and grouping by them would "
                    "produce rows nobody can interpret.\n\n"
                    f"Dimensions available for grouping here: {', '.join(f'`{u}`' for u in usable)}.\n\n"
                    "Ask again naming one of those, or have an admin reclassify "
                    f"`{requested}` as non-identifying if it genuinely isn't sensitive."
                )

        # The other half of the semantic check: a plan that groups by nothing while the question
        # explicitly named a dimension answers a strictly smaller question than the one asked, and
        # a single confident number gives the reader no hint that anything was dropped. Grouping
        # loses nothing — `build_context_statement` restores the overall figure underneath.
        omitted = find_omitted_dimension(question, plan, columns, exclude=not_dimensions)
        if omitted is not None:
            named = next((c for c in columns if c.column_name == omitted), None)
            if named is not None and _is_groupable(named):
                logger.info(
                    "Question named dimension %r but the plan grouped by nothing — adding it.",
                    omitted,
                )
                plan = plan.model_copy(update={"group_by": omitted})

        # The question asked to break results down by something this dataset has no column for.
        # Answering with one overall number would be a real, correct figure to a question nobody
        # asked — the same class of defect as the substituted and omitted dimension checks above.
        unknown = find_unknown_dimension(question, plan, columns, metric_names=known_metric_names)
        if unknown is not None:
            usable = [c.column_name for c in columns if _is_groupable(c)]
            logger.info("Question asked to group by unknown dimension %r — disclosing.", unknown)
            return (
                f"There's no **{unknown}** in this dataset, so I can't break the results down that "
                "way.\n\n"
                f"Dimensions available for grouping here: {', '.join(f'`{u}`' for u in usable)}.\n\n"
                "Ask again naming one of those and I'll compute it over every row."
            )

        validated = validate_plan(plan, dataset, columns, known_metric_names=known_metric_names)
        if validated is None:
            if plan.can_answer:
                logger.info("Aggregation plan failed validation against real columns — falling through: %r", plan)
            return None

        # SEMANTIC UNDERSTANDING — what the metric this plan targets actually MEANS.
        #
        # Placed after validation and before execution because that is the first moment the
        # question "what does this number mean?" has a determinate subject: `validated.metric_label`
        # is the one metric the query will really read, so exactly one metric needs interpreting
        # rather than the 385 in the vocabulary. On a warm cache this is a dictionary lookup.
        interpretation = await self._understand(
            session_factory, dataset, columns, validated.metric_label, question=question
        )
        if interpretation is not None and interpretation.reading.label:
            validated = validated.model_copy(update={"metric_note": interpretation.statement()})
        else:
            # Degradation path, unchanged: the deterministic shape+catalogue caveat. Reached when
            # the reasoner was unavailable or declined to conclude, and it is still true — just
            # less informative than a reading would have been.
            async with session_factory() as session:
                profile = await get_profile(session, dataset, list(columns))
            measured = profile.metric(validated.metric_label)
            if measured is not None:
                validated = validated.model_copy(update={"metric_note": measured.caveat()})

        # Challenge the OPERATION before running it (§semantic/validation.critique_plan).
        plan_verdict = critique_plan(validated.aggregate.value, interpretation)
        if plan_verdict.blocking:
            return plan_verdict.note

        async with session_factory() as session:
            rows = (await session.execute(build_statement(validated, dataset.dataset_id))).all()
            context = build_context_statement(validated, dataset.dataset_id)
            context_row = (await session.execute(context)).one_or_none() if context is not None else None

        overall = context_row[0] if context_row else None
        total_groups = context_row[1] if context_row else None
        answer = format_result(
            validated, rows, overall=overall, total_groups=total_groups,
            # Raw value first, display form beside it — never instead of it. See
            # SemanticInterpretation.present and format_result's own contract.
            present=interpretation.present if interpretation is not None else None,
        )

        # Challenge the RESULT once it exists. The headline figure is the ungrouped value, or the
        # overall baseline under a breakdown — in both cases the number a reader takes away.
        headline = overall if validated.group_by is not None else (rows[0][0] if rows else None)
        result_verdict = critique_result(
            _as_float(headline), validated.aggregate.value, interpretation
        )
        if plan_verdict.ok and result_verdict.ok:
            return answer
        return annotate(
            answer, None,  # the reading is already in `metric_note`; don't state it twice
            plan_note=plan_verdict.note if not plan_verdict.ok else "",
            result_note=result_verdict.note if not result_verdict.ok else "",
        )

    async def _understand(
        self, session_factory, dataset: StructuredDataset,
        columns: list[StructuredDatasetColumn], target: str, *, question: str,
    ):
        """The semantic layer's one call site on the aggregation path — isolated so that a failure
        anywhere inside it degrades this connector to exactly its previous behaviour rather than
        costing the user their answer. Semantics are an improvement to an answer, never a
        precondition for one."""
        try:
            async with session_factory() as session:
                return await understand(
                    session, dataset, target,
                    columns=list(columns),
                    vocabulary=await self._vocabulary(session, dataset),
                    entity_column=entity_column(list(columns)),
                    dataset_context=await self._context_line(session, dataset, columns),
                    question=question,
                )
        except Exception as exc:  # noqa: BLE001 — see docstring
            logger.warning("Semantic interpretation of %r failed (%r); continuing without it.", target, exc)
            return None

    @staticmethod
    async def _vocabulary(session, dataset: StructuredDataset) -> list[str]:
        if not dataset.metric_name_column:
            return []
        names, _ = await list_distinct_column_values(session, dataset.dataset_id, dataset.metric_name_column)
        return names

    @staticmethod
    async def _context_line(session, dataset: StructuredDataset, columns) -> str:
        profile = await get_profile(session, dataset, list(columns))
        return dataset_description(profile, dataset)

    async def _preplan_semantics(
        self, session_factory, *, question: str, dataset: StructuredDataset,
        columns: list[StructuredDatasetColumn], known_metric_names: list[str] | None,
    ) -> dict:
        """Interpretations of the metrics this question names, for the planner's prompt.

        Same isolation posture as `_understand`: this is an improvement to the plan, so a failure
        here must return an empty dict and let planning proceed exactly as it did before."""
        if not known_metric_names:
            return {}
        try:
            async with session_factory() as session:
                return await understand_named(
                    session, dataset, question, known_metric_names,
                    columns=list(columns),
                    entity_column=entity_column(list(columns)),
                    dataset_context=await self._context_line(session, dataset, columns),
                )
        except Exception as exc:  # noqa: BLE001 — see docstring
            logger.warning("Pre-plan semantics failed (%r); planning without them.", exc)
            return {}

    async def _classify_aggregation(
        self, question: str, *, dataset: StructuredDataset,
        columns: list[StructuredDatasetColumn], known_metric_names: list[str] | None,
        semantics: dict | None = None,
    ) -> AggregationPlan:
        from app.providers.model_router import get_model_router

        is_long_format = known_metric_names is not None
        if is_long_format:
            # Relevance-ranked, never a blind alphabetical head — see select_relevant_metrics for
            # the real bug (61% of a 385-metric dataset was invisible to this prompt) this fixes.
            visible_metrics = select_relevant_metrics(known_metric_names, question)
            metric_options = f"a real metric NAME from this list: {json.dumps(visible_metrics)}"
        else:
            numeric_columns = [
                c.column_name for c in columns
                if c.inferred_type in ("integer", "float") and c.classification == "non_identifying"
            ]
            metric_options = f"a real numeric column name from this list: {json.dumps(numeric_columns)}"

        groupable_columns = [c.column_name for c in columns if _is_groupable(c)]
        blocked_columns = [c.column_name for c in columns if not _is_groupable(c)]

        # What the named metrics MEAN, established from the data rather than from their names —
        # the one piece of information this prompt has never had. A planner that knows a metric is
        # a per-entity share can decline to sum it; a planner that sees only the string
        # "Percentage of Time in System - Ambulatory" cannot know it is stored 0–1 and will pick an
        # aggregate whose result reads as a wildly wrong percentage.
        semantic_lines = "\n".join(
            f"  - {name}: {i.reading.describe()} [{i.status.value}]"
            + (f" — {i.reading.rationale}" if i.reading.rationale else "")
            for name, i in (semantics or {}).items()
            if i.reading.label and i.trusted
        )
        # States what the metrics ARE and stops there. An earlier version of this block also told
        # the planner not to sum a per-entity quantity — and that instruction did real damage:
        # asked for "the TOTAL Days with Appointments across all clinicians", the planner quietly
        # returned an average, with nothing in the answer disclosing the swap. Silently answering a
        # different question than the one asked is the same defect this connector already fixed once
        # for substituted dimensions, reintroduced through a prompt.
        #
        # `semantic/validation.critique_plan` is where that judgement belongs, and it warns rather
        # than refuses: the user gets the sum they asked for, plus the reason it is hard to read.
        semantic_context = (
            "WHAT THESE METRICS ACTUALLY ARE (established by inspecting this dataset's own values; "
            "trust it over what the name suggests):\n" + semantic_lines + "\n"
            "Use this to pick the RIGHT METRIC and the right filters. Do not use it to override the "
            "aggregate the question asks for — if the user asks for a total, plan a total.\n"
            if semantic_lines else ""
        )

        prompt = (
            f"{semantic_context}"
            "Decide whether this question about an uploaded dataset can be answered with a real "
            "AGGREGATION (count, sum, average, median, standard deviation, min, max — optionally "
            "grouped, filtered, or ranked/top-N) as opposed to a descriptive/lookup/narrative "
            "question that should be answered a different way (e.g. \"what does this metric "
            "measure\", \"show me a raw row\").\n"
            f"Available columns to group or filter by: {json.dumps(groupable_columns)}\n"
            f"These columns EXIST but are protected and CANNOT be grouped or filtered on: "
            f"{json.dumps(blocked_columns)}. If the question asks to break results down by one of "
            "them, do NOT silently substitute a different column — set can_answer true and put "
            "that column's exact name in `unavailable_dimension` so the user is told plainly.\n"
            f"To aggregate a numeric value (sum/avg/median/stddev/min/max), `metric` must be "
            f"{metric_options}.\n"
            'For "count_distinct", `metric` is instead one of the COLUMN names listed above — '
            '"how many different clinicians/departments/specialties are there" is '
            'count_distinct with `metric` set to that column, NOT a numeric metric name. '
            '"count" alone counts rows and needs no `metric` at all.\n'
            "There is also a SECOND shape, for the analyst question a single aggregate cannot "
            'express: "what are the BEST/WORST performers doing DIFFERENTLY?", "how do the top N '
            'compare to everyone else", "what distinguishes the high performers". That shape '
            'defines a cohort by ranking entities on ONE metric, then contrasts that cohort '
            "against everyone else across EVERY other metric automatically — set "
            'kind="cohort_compare" and fill the cohort_* fields instead of aggregate/metric/'
            "group_by. Use it whenever the question is about what DISTINGUISHES one group from "
            "another, rather than asking for one specific number.\n"
            f"For kind=\"relate\", `target_metric` must be {metric_options}\n"
            "There is a THIRD shape, for association questions: \"what is related to X?\", \"what "
            "goes with higher X?\", \"what drives X?\", \"is Y associated with X?\", \"what "
            "predicts X?\", \"what is linked to X?\". Set kind=\"relate\", put the metric the "
            "question asks ABOUT in `target_metric`, set `cohort_entity_column` to the column "
            "naming the entity, and set `relate_direction` to \"positive\" for \"more/higher X\", "
            "\"negative\" for \"less/lower X\", or \"any\". This rank-correlates that metric "
            "against EVERY other metric in the dataset automatically — you do NOT need to guess "
            "which metrics might be related, and you must NOT substitute a metric you find easier "
            "to reason about for the one the question actually asks about. If the question "
            "describes its target in words rather than naming it (e.g. \"time working outside "
            "normal hours\"), choose the metric from the list whose NAME most directly means "
            "that.\n"
            "When the question CHALLENGES a relationship rather than asking for one — \"could "
            "that just be because some people have heavier workloads?\", \"does it still hold "
            "among people doing similar amounts of work?\", \"is something else explaining "
            "this?\", \"is that just X?\" — still use kind=\"relate\", keep `target_metric` "
            "as the metric under discussion, and ALSO set `control_metric` to the metric that "
            "would have to be held constant to answer it (for workload, pick the metric from the "
            "list that best measures how much work an entity does). Never answer a challenge by "
            "repeating the uncontrolled relationship.\n"
            "Respond with ONLY a JSON object, no prose:\n"
            '{"can_answer": true|false, "kind": "aggregate"|"cohort_compare"|"relate", '
            '"target_metric": "<kind=relate only: the metric the question asks about>", '
            '"relate_direction": "positive"|"negative"|"any", '
            '"control_metric": "<kind=relate only: a metric to hold constant when the question '
            'challenges a relationship, else null>", '
            '"cohort_metric": "<kind=cohort_compare only: the metric whose ranking defines the '
            'cohort>", "cohort_entity_column": "<kind=cohort_compare only: the column naming the '
            'entity being compared, from the groupable columns above>", "cohort_direction": '
            '"highest"|"lowest", "cohort_size": <integer, default 20>, '
            '"aggregate": "count"|"count_distinct"|"sum"|"avg"|'
            '"median"|"stddev"|"min"|"max"|null, "metric": "<see above, or null for count>", '
            '"group_by": "<one of the groupable columns above, or null for a single overall '
            'number>", "filters": '
            '[{"column": "<a groupable column above>", "op": "eq"|"ne"|"gt"|"gte"|"lt"|"lte", '
            '"value": "<a literal value straight from the question text>"}], "order_direction": '
            '"asc"|"desc"|null, "limit": <integer, or null>, "unavailable_dimension": '
            '"<a protected column name from the blocked list, ONLY if the question asks to group '
            'by it; otherwise null>"}\n'
            '"order_direction"/"limit" only matter when group_by is set (a "top N" style '
            "question) — desc for \"highest/best/most\", asc for \"lowest/worst/fewest\".\n"
            "This shape computes exactly ONE aggregate. If the question asks for several at once "
            "(e.g. \"the average AND the spread\", \"how many clinicians, departments and "
            "specialties\"), still answer — pick the SINGLE most central one and set can_answer "
            "true, rather than refusing the whole question: a real computed number for the main "
            "part is far more useful than falling back to an unreliable sample for all of it. "
            "Only set can_answer false when the question genuinely isn't an aggregation at all, "
            "or when no available metric/column fits it.\n"
            f"Question: {question}"
        )
        try:
            router = get_model_router()
            raw = await router.generate(prompt, task=TaskType.REASONING, temperature=0.0)
            plan = AggregationPlan.model_validate(json.loads(raw))
            logger.info(
                "Aggregation classification: can_answer=%s aggregate=%s metric=%r group_by=%r (question=%r)",
                plan.can_answer, plan.aggregate, plan.metric, plan.group_by, question,
            )
            return plan
        except Exception as exc:  # noqa: BLE001 — degrade to the existing sample+narrate path, never error
            logger.warning("Aggregation classification call failed (%r); falling through to sample+narrate.", exc)
            return AggregationPlan(can_answer=False)

    async def _answer(
        self, question: str, dataset_name: str, rows: list[dict], truncated: bool,
        *, dataset: StructuredDataset | None = None,
    ) -> tuple[str, list[dict]]:
        """Returns the narration AND the rows it was actually built from.

        The rows come back because the caller's caveat and its identity check must both describe
        what the model really saw — previously the prompt was cut to a character budget mid-object
        while the caveat still announced the full sample.
        """
        from app.providers.model_router import get_model_router

        # No flat value column survives for a long-format dataset, so pooling across metrics —
        # the single most common invalid operation on this shape — cannot be expressed.
        prepared = qualify_long_format_rows(
            rows,
            dataset.metric_name_column if dataset else None,
            dataset.metric_value_column if dataset else None,
        )
        prepared, payload = fit_rows_to_budget(prepared, _PROMPT_ROW_BUDGET)

        truncation_note = (
            f" (showing {len(prepared)} rows of more — the count above reflects the full dataset)"
            if truncated
            else ""
        )
        # Whatever semantics are ALREADY established for the metrics in this sample. Cache-only, on
        # purpose: the narration path is the fallback for questions the aggregation engine declined,
        # so it must stay cheap, and a metric this tenant has asked about before is exactly the one
        # whose meaning is worth restating. Nothing is interpreted here — that would put up to five
        # model calls in front of a path that already has one.
        semantic_note = _known_semantics_note(dataset, prepared)
        try:
            router = get_model_router()
            answer = await router.generate(
                f"Answer this question using only the data below from the uploaded dataset "
                f"{dataset_name!r}{truncation_note}. Some values may already be de-identified "
                f"tokens (e.g. starting with 'phi_tok_') rather than original names — treat them "
                f"as opaque identifiers, do not claim to know the real value.\n"
                f"{semantic_note}"
                f"Question: {question}\nData: {payload}",
                task=TaskType.REASONING,
                temperature=0.0,
            )
            return answer, prepared
        except Exception:  # noqa: BLE001 — the data itself is still returned; degrade the narration only
            return f"Found {len(rows)} row(s) in {dataset_name!r}.", prepared

    async def test_connection(self, ctx: ConnectorContext) -> bool:
        dataset_id = self._parse_dataset_id(ctx.connection_id)
        if dataset_id is None:
            return False
        async with async_session() as session:
            return await session.get(StructuredDataset, dataset_id) is not None

    @staticmethod
    def _parse_dataset_id(connection_id: str | None) -> uuid.UUID | None:
        if not connection_id:
            return None
        try:
            return uuid.UUID(connection_id)
        except ValueError:
            return None
