"""
Real, general-purpose aggregation over an uploaded dataset's `structured_dataset_rows` — the
target architecture for `data.query_uploads` (agreed 2026-08-09), replacing `TabularConnector`'s
earlier ranking-only stopgap (which only ever supported "top-N by one metric's average, or an
outlier"). Brings uploaded-dataset querying to real parity with `UniversalSqlConnector`
(`app/tools/connectors/universal_sql.py`) for the quantitative half of a question: COUNT, SUM,
AVG, MIN, MAX, an optional GROUP BY, optional filters, ORDER BY, LIMIT — computed by Postgres over
the COMPLETE matching row set, never a bounded sample.

Same two-stage discipline as everything else in this codebase's PHI-adjacent surfaces (the
correction capability, `PhiRedactingConnector`, the ranking stopgap it replaces): an LLM call
proposes a structured `AggregationPlan` from SCHEMA ONLY (real column names/types/classifications,
plus the dataset's own enumerated metric-name list for long-format data) — it is never shown a
single row of actual data at this stage, so no PHI reaches the planning step at all. `validate_plan`
then re-checks every field against this dataset's REAL columns and their REAL current
classification before anything becomes part of a query; a plan that fails validation returns None
and the caller falls through to the existing sample+narrate path, exactly like every other
fail-safe in this codebase. The LLM's output is never interpolated into SQL text — it only ever
selects among validated, real column names that `build_statement` then uses to construct a fully
parameterized SQLAlchemy statement; a filter's VALUE is bound as a real query parameter, never
concatenated.

Numeric aggregation safety: a column can hold a stray malformed value (blank, typo) that would
abort a live CAST if applied unconditionally. `_NUMERIC_RE` (identical shape to
`csv_ingestion.py`'s own `_INT_RE`/`_FLOAT_RE`) is applied as a WHERE-clause regex guard before any
cast — a non-numeric value is excluded from that aggregate the same way `dashboard_analytics.py`'s
own `_numeric()` helper silently excludes it, not an error that aborts the whole query.
"""

from __future__ import annotations

import math
import re
import uuid
from enum import Enum
from typing import TYPE_CHECKING, Callable, Literal

from pydantic import BaseModel
from sqlalchemy import Float, Select, cast, func, literal, select, union_all

from app.core.phi_taxonomy import PhiClassification, is_safe_grouping_column
from app.models.structured_dataset import StructuredDatasetRow

if TYPE_CHECKING:
    from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn

MAX_GROUP_ROWS = 50
"""Ceiling on how many groups a GROUP BY result can return (LIMIT clause) — a real "top N" bound
on the OUTPUT, not the input: the aggregation itself still runs over every matching row regardless
of this cap, unlike the sample-based path it replaces."""

_NUMERIC_RE = re.compile(r"^-?\d+(\.\d+)?$")
"""Same shape as csv_ingestion.py's _INT_RE/_FLOAT_RE combined — used here as a Postgres regex
WHERE-guard (not a Python check) so a malformed value is excluded from an aggregate at the SQL
layer, not fetched into Python first."""

MAX_METRICS_IN_PROMPT = 300
"""How many metric names the classifier prompt can list. A real bound is needed (a
high-cardinality long-format dataset could have thousands), but the bound must never be applied
as a blind alphabetical head — see `select_relevant_metrics`."""

_METRIC_STOPWORDS = frozenset({
    "the", "a", "an", "of", "per", "in", "on", "for", "and", "or", "to", "by", "with", "is", "are",
    "what", "which", "who", "how", "show", "me", "my", "our", "list", "give", "tell", "highest",
    "lowest", "most", "least", "best", "worst", "top", "bottom", "average", "avg", "mean", "total",
    "sum", "count", "number", "many", "much", "across", "all", "each", "their", "them", "they",
    "compared", "compare", "versus", "vs", "between", "from", "that", "this", "these", "those",
})


def _tokens(text: str) -> set[str]:
    return set(_ordered_tokens(text))


def _ordered_tokens(text: str) -> list[str]:
    """Same tokens as `_tokens`, in the order they were written.

    Column names are phrases, not bags: `Clinician Type` and `Type of Clinician` mean the same
    thing precisely because the head noun is identifiable, and a set cannot tell you which token
    that is.
    """
    return [t for t in re.split(r"[^a-z0-9]+", text.lower()) if t and t not in _METRIC_STOPWORDS]


def select_relevant_metrics(
    metric_names: list[str], question: str, *, limit: int = MAX_METRICS_IN_PROMPT
) -> list[str]:
    """Pick which metric names to show the classifier, question-relevance first.

    Real bug found live (2026-08-10, analyst field test): this list used to be truncated as a blind
    `[:limit]` alphabetical head. A real Epic Signal upload has 385 distinct metrics, so every
    metric sorting after position ~150 — 61% of the dataset, including "Time in In Basket per Day"
    (230th) and "Time in System per Day" (318th) — was literally invisible to the classifier and
    could NEVER be aggregated, silently falling back to the 200-row sample path instead. Verified
    by position: "Pajama Time" (136th) routed correctly while "Time in In Basket per Day" (230th)
    did not, for otherwise identical question shapes.

    Ranking by shared words with the question means the metric the user actually asked about is
    present even when the dataset has far more metrics than `limit` — the alphabetical fill after
    it keeps a broad menu visible for questions that don't name a metric outright. Pure string
    matching, no embeddings/LLM: this runs on every aggregation-eligible turn and must stay cheap,
    and it only needs to get the asked-for metric into a candidate list the LLM then chooses from,
    not to make the final choice itself."""
    if len(metric_names) <= limit:
        return metric_names

    q_tokens = _tokens(question)
    scored: list[tuple[int, int, str]] = []
    for name in metric_names:
        name_tokens = _tokens(name)
        overlap = len(q_tokens & name_tokens)
        # A full-phrase substring hit ("pajama time" inside the question) is a much stronger
        # signal than incidental shared words, so it outranks any token overlap.
        phrase = 1 if name.lower() in question.lower() else 0
        scored.append((-phrase, -overlap, name))

    scored.sort()
    return [name for _, _, name in scored[:limit]]


class AggregateOp(str, Enum):
    COUNT = "count"
    """Row count — ignores `metric` entirely (COUNT(*) never reads column content, so no metric/
    numeric-type validation applies)."""
    COUNT_DISTINCT = "count_distinct"
    """Distinct value count of `metric` — never reveals which values exist, only how many are
    distinct, so any real column is an eligible target regardless of PHI classification."""
    SUM = "sum"
    AVG = "avg"
    MIN = "min"
    MAX = "max"
    MEDIAN = "median"
    """Real gap found live (2026-08-10, analyst field test): healthcare operational metrics are
    routinely right-skewed (a handful of extreme after-hours-work outliers drag the mean well above
    the typical clinician), so a mean-only engine actively misleads on exactly the questions an
    analyst asks most. Postgres `percentile_cont(0.5)`, computed over every matching row."""
    STDDEV = "stddev"
    """"What's the spread?" is a first-class analyst question, not an advanced one — without it,
    a reported average carries no indication of whether the population is tight or wildly
    dispersed. Postgres `stddev_samp` (sample, not population — this is a sample of clinicians)."""


class FilterOp(str, Enum):
    EQ = "eq"
    NE = "ne"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"


class AggregationFilter(BaseModel):
    column: str
    op: FilterOp = FilterOp.EQ
    value: str
    """Always a literal drawn from the QUESTION's own text (the LLM never sees row data at
    planning time, so it cannot have gotten this from anywhere else) — bound as a real query
    parameter by `build_statement`, never concatenated into SQL text."""


class AggregationPlan(BaseModel):
    """One LLM call's structured proposal — never trusted directly; see `validate_plan`. Every
    field nullable regardless of whether it "should" have a default: Pydantic only applies a
    field default when a key is entirely ABSENT from the input, not when the LLM explicitly emits
    `null` for it (the exact bug that silently broke the ranking stopgap this module replaces —
    see tabular.py's own comment on `_RankingPlan` for the incident this generalizes the fix for)."""

    can_answer: bool | None = False
    kind: Literal["aggregate", "cohort_compare", "relate"] | None = "aggregate"
    """Which query shape this plan describes. "cohort_compare" answers the analyst's central
    question — "what are the high performers doing DIFFERENTLY?" — which no single aggregate can
    express: it needs one cohort defined by ranking on one metric, then that cohort contrasted
    against everyone else across EVERY other metric at once (see `build_cohort_statement`).

    "relate" answers the other question no aggregate can express — "what is associated with X?" —
    by rank-correlating one metric against every other metric per entity (see
    `build_relate_statement`). Added after a live analyst session (2026-08-12) in which every
    relationship question fell through to the narration sample, which then asserted that
    correlation was impossible on this data and invented associations from single rows."""
    aggregate: AggregateOp | None = None
    metric: str | None = None
    """For COUNT: ignored. For COUNT_DISTINCT/SUM/AVG/MIN/MAX: a real column name (wide-format),
    or a real metric NAME — a value of the dataset's metric_name_column, not a column name
    (long-format; see `validate_plan`'s translation)."""
    group_by: str | None = None
    """A real column to group by, or None for a single overall number."""
    filters: list[AggregationFilter] | None = None
    order_direction: Literal["asc", "desc"] | None = None
    limit: int | None = None

    unavailable_dimension: str | None = None
    """Set when the question asks to break results down by a real column that is PROTECTED on this
    dataset (pseudonymized/redacted), so grouping by it would yield uninterpretable tokens. Exists
    purely so the caller can say that plainly — found live (2026-08-10) answering a "by specialty"
    question grouped by `Department` instead, with nothing disclosing the swap."""

    # --- kind="cohort_compare" only ---
    cohort_metric: str | None = None
    """The real metric NAME whose ranking DEFINES the cohort (e.g. "Pajama Time")."""
    cohort_entity_column: str | None = None
    """The real column naming the entity being ranked/compared (e.g. "Clinician Name")."""
    cohort_direction: Literal["highest", "lowest"] | None = None
    cohort_size: int | None = None

    # --- kind="relate" only (reuses cohort_entity_column for the entity) ---
    target_metric: str | None = None
    """The real metric NAME the question asks what relates TO (e.g. "Time Outside Scheduled
    Hours"). Deliberately a separate field from `cohort_metric`: the two shapes were conflated in
    a first draft, and a plan that half-filled both is exactly the kind of ambiguity
    `validate_relate_plan` cannot resolve safely."""
    control_metric: str | None = None
    """kind="relate" only: a metric to HOLD CONSTANT, set when the question challenges a
    relationship rather than asking for one — "could that just be workload?", "does it still hold
    among people doing similar amounts of work?", "is something else explaining this?". Added
    after a live analyst session (2026-08-12) in which three consecutive confounder challenges
    each returned the identical unconditional correlation table, which reads as confirmation of
    the very finding the analyst was trying to break."""
    relate_direction: Literal["positive", "negative", "any"] | None = None
    """Which sign of relationship the question asked for — "what is associated with MORE X"
    (positive), "with LESS X" (negative), or simply "what relates to X" (any)."""


class ValidatedAggregation(BaseModel):
    """Everything in this model has already been checked against the dataset's REAL columns and
    their REAL current classification — `build_statement` trusts it completely, on purpose."""

    metric_note: str = ""
    """A deterministic sentence about what the metric being reported actually is — its shape and
    the fact that this dataset records no unit for it. Set by the caller from the dataset profile.

    Exists because "192.61" was repeatedly reported as "192.61 hours" for a metric measured in
    minutes. That is not disobedience to fix with an instruction: nothing in the dataset states a
    unit, so the model was filling a hole. Stating the absence in code-authored text closes it."""

    aggregate: AggregateOp
    value_column: str | None
    """The real row_data key to read numbers from — already resolved from a long-format metric
    NAME to its real metric_value_column, or left as-is for a wide-format column. None for COUNT."""
    group_by: str | None
    filters: list[AggregationFilter]
    order_direction: Literal["asc", "desc"] | None
    limit: int | None
    metric_label: str
    """Human-readable label for the thing being aggregated — the metric NAME for long-format, the
    column's own name for wide-format, purely for deterministic result formatting."""


def _column_lookup(columns: list["StructuredDatasetColumn"]) -> dict[str, "StructuredDatasetColumn"]:
    return {c.column_name: c for c in columns}


def _is_group_safe(column: "StructuredDatasetColumn") -> bool:
    """A real column is safe to GROUP BY or FILTER ON if it's non-identifying/passthrough, a
    geography-generalized quasi-identifier (`is_safe_grouping_column`, the same single source of
    truth the dashboard already uses), OR provider_identifier — already an irreversible token by
    the time it's stored, so using it as a group label is exactly as safe as `_entity_column`'s own
    existing precedent (app/core/dashboard_analytics.py) establishes elsewhere in this codebase."""
    return (
        is_safe_grouping_column(column.classification, column.transform_strategy)
        or column.classification == PhiClassification.PROVIDER_IDENTIFIER.value
    )


def _stem(word: str) -> str:
    """Crude, deliberately: enough to make "specialties" match "Specialty" and "departments" match
    "Department", which is the entire job here. A naive rstrip("s") does NOT do this — it leaves
    "specialtie" against "specialty" and silently fails the exact case this exists for."""
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("es") and len(word) > 3:
        return word[:-2]
    if word.endswith("s") and len(word) > 2:
        return word[:-1]
    return word


def question_names_dimension(question: str, column_name: str) -> bool:
    """Did the question actually refer to this column? Word-level and stem-aware, so "specialty",
    "Specialty" and "specialties" all match each other while "department" never matches
    "specialty".

    A multi-word column matches on its HEAD noun (the last token) or on all of its tokens — never
    on any single token. Matching on `any` looked equivalent and is not: it made "how many unique
    CLINICIANS are there?" name the column `Clinician Type`, because the two share the word
    "clinician". That is how a question about people became a breakdown by role — a defensible-
    looking answer arrived at for an invalid reason, which is the hardest kind to notice. The head
    noun is what a column is actually *about*; its qualifiers say which one.
    """
    col = _ordered_tokens(column_name)
    if not col:
        return False
    q_stems = {_stem(w) for w in _tokens(question)}
    if _stem(col[-1]) in q_stems:
        return True
    return len(col) > 1 and all(_stem(t) in q_stems for t in col)


def find_substituted_dimension(
    question: str,
    plan_group_by: str | None,
    columns: list["StructuredDatasetColumn"],
    *,
    exclude: set[str] | None = None,
) -> str | None:
    """Deterministic semantic check: did the question name a REAL dimension of this dataset that
    the plan then quietly ignored in favour of a different one?

    This is the guard that was missing when a "which SPECIALTY has the highest..." question came
    back grouped by `Department` with nothing disclosing the swap (2026-08-10, analyst field test).
    The plan was validated against the SCHEMA — is `Department` a real, safe column? yes — but
    never against the QUESTION, so a correct number answering the wrong question passed every
    check. A wrong number is bad; a right number silently answering a different question is worse,
    because nothing about it looks wrong.

    It also removes most of the observed routing nondeterminism at the point where it matters: two
    runs may still word a plan differently, but a plan that contradicts the question's own named
    dimension is now rejected by code rather than by hoping the model behaves. Determinism here
    comes from a deterministic CONTRACT the model's output must satisfy, not from replacing the
    model with rules.

    `exclude` must carry every column the question could be naming for a reason OTHER than
    grouping — above all the metric being aggregated. "Who generates the most revenue?" names
    `revenue`, but as the thing to MEASURE, not the thing to group BY; without this the check
    "corrects" a perfectly good `group_by=Provider Name` into `group_by=revenue` and returns rows
    grouped by revenue values. Caught by the PHI regression test, which noticed the answer had
    stopped containing protected entity tokens at all — a reminder that a guard added for safety
    can create the very class of wrong answer it was meant to prevent.

    Returns the column the question named but the plan didn't use, or None when there's no
    conflict — including the (common, correct) case where the question names no dimension at all
    and the planner is free to choose."""
    if plan_group_by is None:
        return None
    if question_names_dimension(question, plan_group_by):
        return None  # the plan grouped by exactly what was asked for
    skip = (exclude or set()) | {plan_group_by}
    return _first_named_dimension(question, columns, skip)


def find_omitted_dimension(
    question: str,
    plan: "AggregationPlan",
    columns: list["StructuredDatasetColumn"],
    *,
    exclude: set[str] | None = None,
) -> str | None:
    """The same defect as `find_substituted_dimension`, in its other form: the question named a
    real dimension and the plan grouped by NOTHING, collapsing the whole dataset to one number.

    Found live (2026-08-10, analyst field test) on "how many unique clinicians are represented,
    and how are they distributed across specialties, departments, or other peer groups?" — which
    came back as the bare figure `1146`, correct and less than half an answer, with nothing
    acknowledging that the distribution half had been dropped. Substitution at least answers *a*
    question; omission answers a strictly smaller one, and is just as invisible to the reader,
    because a single confident number looks complete.

    Naming a column is not always asking to group by it — it can be a filter ("...in the Neurology
    department"), the measure itself, or a long-format carrier column. Every such column is
    excluded, so what remains is a dimension the question raised for no other reason.
    """
    if plan.group_by:
        return None
    skip = set(exclude or set())
    # A column the plan already filters on is fully explained by that filter.
    skip.update(f.column for f in (plan.filters or []))
    return _first_named_dimension(question, columns, skip)


_WHICH_DIMENSION = re.compile(
    r"\bwhich\s+([a-z][a-z0-9_\- ]{2,40}?)\s+(?:has|have|had|is|are|shows?|scores?|spends?|reports?)\b",
    re.IGNORECASE,
)
"""Catches the "which X has the highest ..." construction, where X is the thing to break down by."""


def find_unknown_dimension(
    question: str,
    plan: "AggregationPlan",
    columns: list["StructuredDatasetColumn"],
    *,
    metric_names: list[str] | None = None,
) -> str | None:
    """The third form of the silently-answered-different-question defect: the question asks to break
    results down by something THIS DATASET DOES NOT HAVE, and the plan quietly returns one overall
    number instead.

    Its two siblings — `find_substituted_dimension` and `find_omitted_dimension` — both assume the
    named dimension is real, and neither fires when it is not. That gap used to be covered by
    accident: the classifier tended to decline such questions outright and the sample path refused
    the superlative. Giving the planner semantic context about the metric removed the accident — it
    now knows the metric well enough to compute a confident `avg(Pajama Time)` and drop
    `totally_made_up_dimension` without comment. Caught by the benchmark contract written for
    exactly this failure, which had been passing for the wrong reason.

    Deliberately narrow. It fires only on an explicit "which X has/is/shows ..." construction, only
    when the plan grouped by nothing, and only when X matches no real column and no metric name —
    so a question naming a genuine dimension, or naming the measure itself, passes straight
    through.
    """
    if plan.group_by:
        return None
    match = _WHICH_DIMENSION.search(question)
    if match is None:
        return None
    phrase = match.group(1).strip()
    tokens = _tokens(phrase)
    if not tokens:
        return None
    stems = _significant(tokens)
    if not stems:
        return None
    # Against COLUMNS, any shared token clears the phrase — far looser than
    # `question_names_dimension`, and deliberately so, because the two answer different questions.
    # That one asks "is this column the one being named?", and its head-noun rule correctly refuses
    # to match "clinician" against `Clinician Name`. This asks "does this dataset contain anything
    # of the sort?", where refusing that match would declare a real column nonexistent. A dataset
    # has a handful of short column names, so a chance collision is unlikely.
    if any(stems & _significant(_tokens(c.column_name)) for c in columns):
        return None
    # Against METRIC NAMES the same rule is far too loose, and measured as such: one shared token
    # across 385 long names is nearly guaranteed. `totally_made_up_dimension` was cleared by
    # "In Basket Messages Received per Day - Follow-up Reminder", on the strength of "up". So the
    # phrase must be CONTAINED in the metric's own words — it names that metric, or part of it.
    for name in metric_names or ():
        if stems <= _significant(_tokens(name)):
            return None
    return phrase


def _significant(tokens: set[str]) -> set[str]:
    """Stemmed tokens long enough to carry meaning. Two-letter fragments like "up" match by
    accident far more often than they match by intent."""
    return {_stem(t) for t in tokens if len(t) >= 3}


def _first_named_dimension(
    question: str, columns: list["StructuredDatasetColumn"], skip: set[str]
) -> str | None:
    """The dimension the question names EARLIEST, not the one that happens to sort first.

    A question may name several ("...across specialties, departments, or other peer groups"), and
    the column list arrives in whatever order the database returned it — so picking the first
    match made the choice depend on storage order rather than on what was asked. Question order is
    the only signal available about emphasis, and unlike column order it is at least the author's.
    """
    # Position is measured in stemmed question TOKENS, not characters: "specialties" contains no
    # substring "specialty", so a character search would rank the column the question named first
    # as if it were never named at all.
    question_stems = [_stem(t) for t in _ordered_tokens(question)]

    best: tuple[int, str] | None = None
    for column in columns:
        if column.column_name in skip:
            continue
        if not question_names_dimension(question, column.column_name):
            continue
        head = _stem(_ordered_tokens(column.column_name)[-1])
        position = question_stems.index(head) if head in question_stems else len(question_stems)
        if best is None or position < best[0]:
            best = (position, column.column_name)
    return best[1] if best else None


def validate_plan(
    plan: AggregationPlan,
    dataset: "StructuredDataset",
    columns: list["StructuredDatasetColumn"],
    *,
    known_metric_names: list[str] | None = None,
) -> ValidatedAggregation | None:
    """Returns None for ANY validation failure — the caller's only correct response to None is to
    fall through to the existing sample+narrate path, never to raise or claim a partial answer."""
    if not plan.can_answer or plan.aggregate is None:
        return None

    by_name = _column_lookup(columns)
    is_long_format = bool(dataset.metric_name_column and dataset.metric_value_column)
    filters: list[AggregationFilter] = list(plan.filters or [])

    value_column: str | None = None
    metric_label = ""

    if plan.aggregate == AggregateOp.COUNT:
        pass  # COUNT(*) needs no metric at all
    elif plan.aggregate == AggregateOp.COUNT_DISTINCT:
        # COUNT DISTINCT always targets a real COLUMN, never a long-format metric NAME — "how many
        # distinct clinicians are there" counts values of the `Clinician Name` column, which is not
        # and never will be an entry in `known_metric_names`. Routing it through the long-format
        # metric translation below (as every other op correctly is) made that entire question class
        # structurally impossible on exactly the datasets where it's asked most — found live
        # (2026-08-10, analyst field test) as a "how many clinicians/departments/specialties"
        # question falling back to the 200-row sample and answering "1, 1, 1" against a true
        # 1146/243/73. Counting distinct values never reveals WHICH values exist, only how many, so
        # any real column is a safe target regardless of PHI classification.
        if not plan.metric:
            return None
        if plan.metric not in by_name:
            return None
        value_column = plan.metric
        metric_label = plan.metric
    else:
        if not plan.metric:
            return None
        if is_long_format:
            if known_metric_names is not None and plan.metric not in known_metric_names:
                return None  # not a real metric name on this dataset — never trust it blindly
            value_column = dataset.metric_value_column
            metric_label = plan.metric
            filters = [
                *filters,
                AggregationFilter(column=dataset.metric_name_column, op=FilterOp.EQ, value=plan.metric),
            ]
        else:
            column = by_name.get(plan.metric)
            if column is None:
                return None
            metric_label = plan.metric
            if column.inferred_type not in ("integer", "float"):
                return None
            if column.classification != PhiClassification.NON_IDENTIFYING.value:
                return None
            value_column = plan.metric

    group_by = plan.group_by
    if group_by is not None:
        column = by_name.get(group_by)
        if column is None or not _is_group_safe(column):
            return None

    for f in filters:
        if is_long_format and f.column == dataset.metric_name_column:
            continue  # the implicit metric-name filter added above — always trusted
        column = by_name.get(f.column)
        if column is None or not _is_group_safe(column):
            return None

    limit = plan.limit
    if limit is not None:
        limit = max(1, min(limit, MAX_GROUP_ROWS))
    elif group_by is not None:
        limit = 10  # a real, sane default for an unbounded "top N" ask — never literally unbounded

    return ValidatedAggregation(
        aggregate=plan.aggregate,
        value_column=value_column,
        group_by=group_by,
        filters=filters,
        order_direction=plan.order_direction,
        limit=limit,
        metric_label=metric_label,
    )


def _row_expr(column: str):
    return StructuredDatasetRow.row_data[column].astext


_FILTER_OPS = {
    FilterOp.EQ: lambda expr, value: expr == value,
    FilterOp.NE: lambda expr, value: expr != value,
    FilterOp.GT: lambda expr, value: expr > value,
    FilterOp.GTE: lambda expr, value: expr >= value,
    FilterOp.LT: lambda expr, value: expr < value,
    FilterOp.LTE: lambda expr, value: expr <= value,
}


def build_statement(query: ValidatedAggregation, dataset_id: uuid.UUID) -> Select:
    """Every value in `query` has already passed `validate_plan` — this function's only job is to
    turn already-safe, already-real fields into a real, fully parameterized SQLAlchemy statement.
    Filter VALUES are bound as real bind parameters via normal SQLAlchemy comparison operators
    (`expr == value`), never string-concatenated — the same safety property `.astext == literal`
    already has everywhere else this codebase compares a JSONB field to a caller-supplied value."""
    predicates = [StructuredDatasetRow.dataset_id == dataset_id]
    for f in query.filters:
        expr = _row_expr(f.column)
        predicates.append(_FILTER_OPS[f.op](expr, f.value))

    if query.aggregate == AggregateOp.COUNT:
        agg_expr = func.count()
    elif query.aggregate == AggregateOp.COUNT_DISTINCT:
        agg_expr = func.count(func.distinct(_row_expr(query.value_column)))
    else:
        value_expr = _row_expr(query.value_column)
        predicates.append(value_expr.is_not(None))
        predicates.append(value_expr.op("~")(_NUMERIC_RE.pattern))
        numeric_expr = cast(value_expr, Float)
        if query.aggregate == AggregateOp.MEDIAN:
            # Ordered-set aggregate — `percentile_cont(0.5) WITHIN GROUP (ORDER BY x)`, not a
            # plain function call, so it can't go through the simple mapping below.
            agg_expr = func.percentile_cont(0.5).within_group(numeric_expr.asc())
        else:
            agg_expr = {
                AggregateOp.SUM: func.sum,
                AggregateOp.AVG: func.avg,
                AggregateOp.MIN: func.min,
                AggregateOp.MAX: func.max,
                AggregateOp.STDDEV: func.stddev_samp,
            }[query.aggregate](numeric_expr)

    if query.group_by is not None:
        group_expr = _row_expr(query.group_by)
        predicates.append(group_expr.is_not(None))
        stmt = (
            select(
                group_expr.label("group_value"),
                agg_expr.label("agg_value"),
                # How many rows actually fed each group's number. Real defect found live
                # (2026-08-10, analyst field test): "which specialty has the highest average Time
                # Outside Scheduled Hours" returned `Nutrition — 81.26`, correct arithmetic but
                # computed from a SINGLE clinician, presented identically to a specialty-wide
                # figure backed by hundreds. An analyst acting on that would be chasing one
                # person's schedule as though it were a specialty-level pattern. The count is not
                # decoration — it is what makes the ranking safe to act on.
                func.count().label("group_n"),
            )
            .where(*predicates)
            .group_by(group_expr)
        )
        direction = query.order_direction or "desc"
        order_col = stmt.selected_columns.agg_value
        stmt = stmt.order_by(order_col.desc() if direction == "desc" else order_col.asc())
        if query.limit is not None:
            stmt = stmt.limit(query.limit)
        return stmt

    return select(agg_expr.label("agg_value")).where(*predicates)


def build_context_statement(query: ValidatedAggregation, dataset_id: uuid.UUID) -> Select | None:
    """The two facts a grouped result is uninterpretable without: the overall figure across all
    groups, and how many groups there really are.

    Found live (2026-08-10, analyst field test) on the same question twice. Asked how many
    clinicians there are and how they distribute across specialties, one run returned a ranked
    list of ten specialties — correct numbers, no total, and no indication that 63 further
    specialties existed below the tenth. "`Orthopaedic Surgery` — 152" means something entirely
    different against a population of 200 than against 1146, and a top-ten list that does not say
    it is a top ten reads as the whole picture. Neither omission is visible to the reader, which
    is precisely why the code supplies both rather than hoping the question asked for them.

    Returns None for an ungrouped query, which is already its own overall figure.
    """
    if query.group_by is None:
        return None
    overall = build_statement(
        query.model_copy(update={"group_by": None, "limit": None}), dataset_id
    )
    group_expr = _row_expr(query.group_by)
    # Reuse the overall query's own WHERE verbatim (not its `.clauses`, which only exist when
    # there is more than one predicate) so the group count is filtered exactly as the rows that
    # produced the breakdown were — including the numeric guards `build_statement` adds itself.
    total_groups = (
        select(func.count(func.distinct(group_expr)))
        .where(overall.whereclause, group_expr.is_not(None))
        .scalar_subquery()
    )
    return overall.add_columns(total_groups.label("total_groups"))


def format_result(
    query: ValidatedAggregation,
    rows: list,
    *,
    overall=None,
    total_groups: int | None = None,
    present: "Callable[[float], str] | None" = None,
) -> str:
    """Deterministic, code-authored — never LLM-narrated. Every number here came directly out of
    a real Postgres aggregate computed over every matching row; narrating it through an LLM would
    only reintroduce the exact risk (an invented/rounded/misattributed figure) this whole module
    exists to remove. Matches the same posture `TabularConnector`'s sample-caveat and the ranking
    stopgap it replaces both already established.

    `overall`/`total_groups` come from `build_context_statement` and are optional so an existing
    caller keeps working — but a grouped answer without them is missing its own denominator, so
    the connector always supplies them.

    `present` renders one metric value. It is how a semantic interpretation reaches the output
    (`SemanticInterpretation.present`) without this module knowing anything about interpretation:
    the contract is that whatever it returns must still contain the raw number, so a display form
    is added beside the value and never substituted for it. Group sizes are deliberately NOT passed
    through it — `n=76` is a row count, not a measurement, and rescaling it would be nonsense.
    """
    render = present or _plain
    op_label = {
        AggregateOp.COUNT: "Count",
        AggregateOp.COUNT_DISTINCT: f"Distinct count of {query.metric_label}",
        AggregateOp.SUM: f"Sum of {query.metric_label}",
        AggregateOp.AVG: f"Average of {query.metric_label}",
        AggregateOp.MIN: f"Minimum of {query.metric_label}",
        AggregateOp.MAX: f"Maximum of {query.metric_label}",
        AggregateOp.MEDIAN: f"Median of {query.metric_label}",
        AggregateOp.STDDEV: f"Standard deviation of {query.metric_label}",
    }[query.aggregate]

    note = f"\n\nℹ️ {query.metric_note}" if query.metric_note else ""

    if query.group_by is None:
        value = rows[0][0] if rows else None
        value_text = "0" if value is None else render(value) if isinstance(value, float) else str(value)
        return (
            f"**{op_label}** (computed over every matching row in the full dataset): "
            f"**{value_text}**{note}"
        )

    if not rows:
        return f"**{op_label}**, grouped by `{query.group_by}` — no matching rows found."

    lines = "\n".join(
        f"{i + 1}. `{group}` — {render(value)} (n={n})" if isinstance(value, float)
        else f"{i + 1}. `{group}` — {value} (n={n})"
        for i, (group, value, n) in enumerate(rows)
    )
    thin = [f"`{group}`" for group, _, n in rows if n < MIN_GROUP_ROWS_TO_TRUST]
    caveat = (
        f"\n\n⚠️ {', '.join(thin)} rest on fewer than {MIN_GROUP_ROWS_TO_TRUST} observations — "
        "treat those as individual cases, not group-level patterns."
        if thin else ""
    )
    shown = (
        f" — showing the top {len(rows)} of {total_groups}"
        if total_groups is not None and total_groups > len(rows) else ""
    )
    baseline = _baseline_line(query, overall, op_label, rows, total_groups, render=render)
    return (
        f"**{op_label}**, grouped by `{query.group_by}`{shown} "
        f"(computed over every matching row in the full dataset, not a sample):\n\n"
        f"{lines}{baseline}{caveat}{note}"
    )


def _plain(value: float) -> str:
    return f"{value:.6g}"


def _baseline_line(
    query: ValidatedAggregation,
    overall,
    op_label: str,
    rows: list,
    total_groups: int | None,
    *,
    render: "Callable[[float], str]" = _plain,
) -> str:
    """The all-groups figure, stated under every breakdown that has one.

    A ranked list answers "who is highest"; only the overall figure answers "highest compared to
    what". Supplying it unconditionally rather than when the question happens to ask for it means
    no breakdown can be read out of proportion for want of a denominator.
    """
    if overall is None:
        return ""
    value = render(overall) if isinstance(overall, float) else f"{overall}"
    line = f"\n\n**Overall (all groups combined): {value}**"

    if query.aggregate is AggregateOp.COUNT_DISTINCT and total_groups is not None:
        complete = total_groups <= len(rows)
        summed = sum(r[1] for r in rows if r[1] is not None)
        if complete and overall and summed > overall:
            overlap = summed - overall
            verb = "appears" if overlap == 1 else "appear"
            line += (
                f"\n\nℹ️ The per-`{query.group_by}` counts sum to {summed:g}, more than the "
                f"{overall:g} distinct overall, because {overlap:g} of them {verb} under more "
                f"than one `{query.group_by}`. Both figures are correct; they answer different "
                "questions."
            )
    return line


# ---------------------------------------------------------------------------
# Cohort comparison — "what are the high performers doing DIFFERENTLY?"
# ---------------------------------------------------------------------------

MIN_COHORT_ROWS_PER_METRIC = 5
"""Absolute floor on real numeric observations per side. Same "never compute a comparison on a
statistically meaningless handful" discipline `dashboard_analytics.MIN_PEER_GROUP_SIZE` already
established for peer groups."""

MIN_COHORT_COVERAGE = 0.5
"""The floor above is necessary but NOT sufficient, found by inspecting a real contrast
(2026-08-10): with only the absolute floor, a 50-clinician cohort's ranking was topped by metrics
just 5 or 6 of them happened to report — "1684% higher (n=5)" outranking a well-powered "148%
higher (n=50)". Ranking by relative difference alone structurally favours sparse, high-variance
metrics, which is precisely the noise an analyst must not be sent chasing. Requiring a metric to
be reported by at least half the cohort before it can appear makes the ranking reflect real,
population-level differences instead of small-sample artifacts."""

MAX_COHORT_SIZE = 200
DEFAULT_COHORT_SIZE = 20
MIN_GROUP_ROWS_TO_TRUST = 5
"""Below this many contributing rows, a group's aggregate describes individuals rather than a
group-level pattern. Not used to HIDE such a group (an analyst may legitimately want to see a
thinly-covered specialty) — only to flag it, so a "highest average" ranking can never present a
one-person group as though it were a population finding. Found live: a specialty ranking was
topped by a specialty with exactly one clinician in it."""

MIN_RELATIVE_DIFFERENCE = 0.05
"""A metric must differ by at least this much between cohort and rest to be reported at all.
Caught by this module's own test: a metric with an identical average on both sides was being
listed under "what they do differently" as a "0% lower" difference. Anything under a few percent
is not a differentiator an analyst should be handed — it is the answer to a question nobody
asked, padding a findings list that should contain only real signal."""

MAX_CONTRAST_METRICS = 15
"""How many of the most-differentiating metrics a contrast reports. The SQL still evaluates EVERY
metric in the dataset — this bounds only what's shown, so the answer stays readable."""


class ValidatedCohortComparison(BaseModel):
    cohort_metric: str
    entity_column: str
    metric_name_column: str
    metric_value_column: str
    direction: Literal["highest", "lowest"]
    cohort_size: int


def validate_cohort_plan(
    plan: AggregationPlan,
    dataset: "StructuredDataset",
    columns: list["StructuredDatasetColumn"],
    *,
    known_metric_names: list[str] | None,
) -> ValidatedCohortComparison | None:
    """Returns None for ANY validation failure — caller falls through, same contract as
    `validate_plan`. Long-format only: a cohort contrast needs (entity, metric, value) triples,
    which a long-format dataset already stores natively. A wide-format dataset would need each
    numeric column unpivoted into that shape first — a genuinely different SQL construction, left
    unbuilt rather than half-built (this codebase's standing "don't ship a guess" posture)."""
    if not plan.can_answer or plan.kind != "cohort_compare":
        return None
    if not (dataset.metric_name_column and dataset.metric_value_column):
        return None
    if not plan.cohort_metric or not plan.cohort_entity_column:
        return None
    if known_metric_names is not None and plan.cohort_metric not in known_metric_names:
        return None

    by_name = _column_lookup(columns)
    entity = by_name.get(plan.cohort_entity_column)
    if entity is None or not _is_group_safe(entity):
        return None

    size = plan.cohort_size or DEFAULT_COHORT_SIZE
    return ValidatedCohortComparison(
        cohort_metric=plan.cohort_metric,
        entity_column=plan.cohort_entity_column,
        metric_name_column=dataset.metric_name_column,
        metric_value_column=dataset.metric_value_column,
        direction=plan.cohort_direction or "highest",
        cohort_size=max(2, min(size, MAX_COHORT_SIZE)),
    )


def build_cohort_statement(query: ValidatedCohortComparison, dataset_id: uuid.UUID) -> Select:
    """Two real SQL passes in one statement, over EVERY matching row — never a sample:

    1. `cohort` CTE — rank entities by their own average of `cohort_metric`, take the top/bottom N.
    2. Main query — for every metric in the dataset, compute the cohort's average and everyone
       else's average side by side (Postgres `FILTER` aggregates), plus each side's observation
       count so `format_cohort_result` can suppress statistically meaningless contrasts.

    Ordering the OUTPUT by relative difference is deliberately left to Python
    (`format_cohort_result`): the comparison is only meaningful after both sides clear
    MIN_COHORT_ROWS_PER_METRIC, and expressing that filter-then-rank in SQL would need another
    nesting level for no real benefit at this result size (one row per metric)."""
    entity_expr = _row_expr(query.entity_column)
    metric_expr = _row_expr(query.metric_name_column)
    value_expr = _row_expr(query.metric_value_column)
    numeric_value = cast(value_expr, Float)
    is_numeric = value_expr.op("~")(_NUMERIC_RE.pattern)

    cohort_cte = (
        select(entity_expr.label("entity"))
        .where(
            StructuredDatasetRow.dataset_id == dataset_id,
            metric_expr == query.cohort_metric,
            entity_expr.is_not(None),
            is_numeric,
        )
        .group_by(entity_expr)
        .order_by(
            func.avg(numeric_value).desc() if query.direction == "highest" else func.avg(numeric_value).asc()
        )
        .limit(query.cohort_size)
        .cte("cohort")
    )

    in_cohort = entity_expr.in_(select(cohort_cte.c.entity))
    return (
        select(
            metric_expr.label("metric"),
            func.avg(numeric_value).filter(in_cohort).label("cohort_avg"),
            func.avg(numeric_value).filter(~in_cohort).label("rest_avg"),
            func.count().filter(in_cohort).label("cohort_n"),
            func.count().filter(~in_cohort).label("rest_n"),
        )
        .where(
            StructuredDatasetRow.dataset_id == dataset_id,
            entity_expr.is_not(None),
            value_expr.is_not(None),
            is_numeric,
        )
        .group_by(metric_expr)
    )


def format_cohort_result(query: ValidatedCohortComparison, rows: list) -> str:
    """Deterministic, code-authored — every number came straight out of Postgres. Ranks metrics by
    RELATIVE difference (not absolute), so a metric measured in thousands can't automatically
    outrank a rate measured in fractions purely because of its units."""
    # The absolute floor must never exceed the cohort itself — caught by this module's own test
    # on a 4-member cohort, where a bare max(5, ...) demanded 5 observations from 4 entities and
    # made every contrast impossible. Small datasets must stay analysable, just proportionally
    # stricter: a 4-member cohort requires all 4 to report; a 50-member cohort requires 25.
    min_cohort_n = max(
        1,
        min(MIN_COHORT_ROWS_PER_METRIC, query.cohort_size),
        math.ceil(query.cohort_size * MIN_COHORT_COVERAGE),
    )
    # The rest side needs the same cap-by-what's-possible treatment: on a real 151K-row dataset
    # "everyone else" is thousands of rows and a flat floor of 5 is trivially met, but on a small
    # dataset the non-cohort side can legitimately be smaller than that floor — applying it raw
    # there silently dropped every genuine contrast (caught by this module's own 8-entity test).
    min_rest_n = max(1, min(MIN_COHORT_ROWS_PER_METRIC, min_cohort_n))
    contrasts = []
    for metric, cohort_avg, rest_avg, cohort_n, rest_n in rows:
        if cohort_avg is None or rest_avg is None:
            continue
        if cohort_n < min_cohort_n or rest_n < min_rest_n:
            continue
        if metric == query.cohort_metric:
            continue  # the defining metric itself — differing is tautological, not a finding
        denom = abs(rest_avg)
        if denom < 1e-9:
            continue  # no meaningful relative comparison against a ~zero baseline
        rel = (cohort_avg - rest_avg) / denom
        if abs(rel) < MIN_RELATIVE_DIFFERENCE:
            continue
        contrasts.append((abs(rel), rel, metric, cohort_avg, rest_avg, cohort_n))

    if not contrasts:
        return (
            f"Compared the {query.cohort_size} `{query.entity_column}` entries with the "
            f"{query.direction} **{query.cohort_metric}** against everyone else, but no other "
            f"metric was reported by enough of the cohort (at least {min_cohort_n} of "
            f"{query.cohort_size}) to support a meaningful contrast."
        )

    contrasts.sort(reverse=True)
    label = "highest" if query.direction == "highest" else "lowest"
    lines = []
    for _, rel, metric, cohort_avg, rest_avg, cohort_n in contrasts[:MAX_CONTRAST_METRICS]:
        arrow = "higher" if rel > 0 else "lower"
        lines.append(
            f"- **{metric}** — cohort {cohort_avg:.6g} vs rest {rest_avg:.6g} "
            f"(**{abs(rel) * 100:.0f}% {arrow}**, n={cohort_n})"
        )

    return (
        f"**What the {query.cohort_size} `{query.entity_column}` entries with the {label} "
        f"**{query.cohort_metric}** do differently** — every metric in the dataset compared "
        f"cohort-vs-rest over all matching rows, ranked by relative difference:\n\n"
        + "\n".join(lines)
        + _directional_balance_note(contrasts, query)
        + "\n\nThese are *associations measured across the full dataset*, not proven causes — "
        "a difference here is a lead worth investigating, not evidence that changing the metric "
        "would change the outcome."
    )


MAX_ONE_DIRECTIONAL_SHARE = 0.7
"""Above this share of comparable metrics moving the same way, a contrast is describing the
cohort's overall activity level rather than any specific practice. Set from measurement on real
data rather than taste: the cohort with the highest after-hours work differed in a genuinely mixed
way (91 metrics lower, 94 higher — it does some things more and others less), while the cohort with
the lowest In Basket time was lower on 88 of 116 (76%). The threshold sits between them."""


def _directional_balance_note(contrasts: list, query: ValidatedCohortComparison) -> str:
    """Warn when a cohort differs the SAME way on nearly everything.

    Found live (2026-08-10, analyst field test) on "which automation is associated with lower
    workload?". The engine anchored on the lowest In Basket time and reported, correctly and in
    order of effect size, that the cohort used 100% less of one automation after another — read
    naively, that automation is associated with *more* work. But that cohort was lower on 76% of
    all comparable metrics: it is not a cohort that eschews automation, it is a cohort that
    registers less of everything, and each "100% lower" line is one more symptom of the same
    single fact rather than an independent finding.

    A reader given fifteen such lines will count fifteen pieces of evidence. Saying so plainly is
    the difference between a list of numbers and an interpretation of them — and it is decided
    from the contrast's own arithmetic, so no knowledge of what the metrics mean is required.
    """
    if len(contrasts) < 10:
        return ""  # too few comparisons for a share to mean anything
    higher = sum(1 for _, rel, *_ in contrasts if rel > 0)
    lower = len(contrasts) - higher
    dominant, share = ("higher", higher / len(contrasts)) if higher >= lower else ("lower", lower / len(contrasts))
    if share < MAX_ONE_DIRECTIONAL_SHARE:
        return ""
    return (
        f"\n\n⚠️ **Read this contrast as one finding, not many.** This cohort is {dominant} on "
        f"{share * 100:.0f}% of the {len(contrasts)} metrics compared — a broad shift in overall "
        f"activity level, not a specific difference in practice. The individual lines above are "
        f"largely restatements of that single fact, so treat them as one signal about how much "
        f"this cohort does, not as separate evidence about what it does differently. A cohort "
        f"whose differences are genuinely behavioural shows a mix of higher and lower."
    )


# ---------------------------------------------------------------------------
# Relationship — "what is associated with X?"
# ---------------------------------------------------------------------------

MIN_PAIRS_FOR_CORRELATION = 30
"""Entities that report BOTH metrics, below which a correlation is not reported at all. A
coefficient computed on a handful of entities swings wildly with one outlier, and the analyst
question this answers ("what relates to X?") is precisely the one where a spurious 0.9 does the
most damage — it becomes the thing they investigate next."""

MIN_ABS_RHO = 0.2
"""Below this, a relationship is not worth an analyst's attention even when it is real: at
n=1,000 a rho of 0.1 is statistically distinguishable from zero and practically meaningless.
Reporting it pads the list with noise that reads as signal."""

MAX_RELATED_METRICS = 15
"""How many relationships are reported. Every metric in the dataset is still CORRELATED — this
bounds only what's shown."""

LOW_COVERAGE_SHARE = 0.85
"""Below this share of the dataset's entities reporting the target metric, the relationship set is
disclosed as describing a subpopulation. Found live on Epic Signal: `Pajama Time` and `Time
Outside Scheduled Hours` are reported by 784 of 1,147 clinicians, and 'what relates to after-hours
work' silently meant 'among the 68% who record any'. The missing third is not random — it is
whoever the metric is not collected for — so every correlation here is conditional on that."""


def entity_column_candidates(
    columns: list["StructuredDatasetColumn"], dataset: "StructuredDataset"
) -> list[str]:
    """Columns that could plausibly name the ENTITY a correlation is computed per, best first.

    A correlation needs the finest-grained safe column — the thing there are many of — and picking
    the wrong one is not a cosmetic error: correlating per-department when the entity is per-
    clinician silently computes a different analysis on a fraction of the sample size. Caught by
    this module's own test, where "the first group-safe column" chose the department.

    Order is by cardinality, which only the database knows, so this returns candidates and leaves
    the counting to the caller. Excluded outright: the long-format metric-name and metric-value
    carriers (grouping by either is nonsense here), and float columns, whose thousands of distinct
    values would win a cardinality contest while naming no entity at all."""
    blocked = {dataset.metric_name_column, dataset.metric_value_column}
    identifiers = [
        c.column_name for c in columns
        if c.classification == PhiClassification.PROVIDER_IDENTIFIER.value
        and c.column_name not in blocked
    ]
    others = [
        c.column_name for c in columns
        if _is_group_safe(c) and c.column_name not in blocked
        and c.inferred_type != "float" and c.column_name not in identifiers
    ]
    return identifiers + others


MAX_WIDE_COLUMNS = 60
"""How many numeric columns a wide-format correlation may span. Each becomes one arm of a UNION
ALL, so this bounds the statement's size; 60 comfortably covers an operational export while
refusing to build a thousand-arm query for a pathologically wide sheet."""


class ValidatedRelationship(BaseModel):
    target_metric: str
    entity_column: str
    """Empty for a wide-format dataset, where the ROW is the entity and there is nothing to
    group by."""
    metric_name_column: str
    metric_value_column: str
    wide_columns: list[str] = []
    """Wide format only: the numeric columns to correlate the target against. Empty for long
    format, where the metric names come from the data instead."""
    direction: Literal["positive", "negative", "any"] = "any"
    """Recorded, but deliberately NOT used to filter. Asked "what is associated with a HIGHER
    on-time delivery rate?", a positive-only filter returned 1 of 9 real relationships and hid the
    strongest one (an equipment-age metric at rho -0.72) purely because its sign was negative.
    What rises with a metric and what falls with it are both associations with it, and the sign is
    already on every line. Found live, 2026-08-12."""
    control_metric: str | None = None
    """When set, every coefficient is reported BOTH raw and with this metric partialled out —
    the "could this just be workload?" check. See `build_relate_statement`."""


def validate_relate_plan(
    plan: AggregationPlan,
    dataset: "StructuredDataset",
    columns: list["StructuredDatasetColumn"],
    *,
    known_metric_names: list[str] | None,
) -> ValidatedRelationship | None:
    """Returns None for ANY validation failure — caller falls through, same contract as
    `validate_plan` and `validate_cohort_plan`. Long-format only, for the same reason the cohort
    contrast is: (entity, metric, value) triples are what a correlation needs, and a wide-format
    dataset would need every numeric column unpivoted into that shape first."""
    if not plan.can_answer or plan.kind != "relate":
        return None
    if not plan.target_metric:
        return None

    if not (dataset.metric_name_column and dataset.metric_value_column):
        # WIDE format: one row IS one entity and the metrics are the numeric columns, so no pivot
        # is needed and no entity column has to be resolved. Supporting only long format here was
        # a real generalization failure, not a principled boundary — Epic Signal and DHIS2 happen
        # to be long, while most operational exports (logistics, retail, manufacturing) are wide,
        # and on those the entire relationship capability was silently unavailable.
        numeric = [
            c.column_name for c in columns
            if c.inferred_type in ("integer", "float") and _is_group_safe(c)
        ]
        if plan.target_metric not in numeric or len(numeric) < 2:
            return None
        control = plan.control_metric
        if control not in numeric or control == plan.target_metric:
            control = None
        return ValidatedRelationship(
            target_metric=plan.target_metric,
            entity_column="",
            metric_name_column="",
            metric_value_column="",
            wide_columns=[c for c in numeric if c != plan.target_metric][:MAX_WIDE_COLUMNS],
            direction=plan.relate_direction or "any",
            control_metric=control,
        )

    if known_metric_names is not None and plan.target_metric not in known_metric_names:
        return None

    # The entity is a property of the dataset, not a judgement call, so the caller may RESOLVE it
    # (see `entity_column_candidates`) and pass it in when the plan leaves it out, rather than the
    # plan being discarded. Found live (2026-08-12): the classifier correctly chose kind="relate"
    # and named the right target metric, then left `cohort_entity_column` null because the JSON
    # template documents that field as cohort_compare-only — and a correct plan was thrown away
    # over a field the data already answers.
    name = plan.cohort_entity_column
    if not name:
        return None

    entity = _column_lookup(columns).get(name)
    if entity is None or not _is_group_safe(entity):
        return None

    control = plan.control_metric
    if control and known_metric_names is not None and control not in known_metric_names:
        control = None  # an unknown control is dropped, not fatal — the raw answer is still true
    if control == plan.target_metric:
        control = None  # partialling a metric out of itself is meaningless

    return ValidatedRelationship(
        control_metric=control,
        target_metric=plan.target_metric,
        entity_column=name,
        metric_name_column=dataset.metric_name_column,
        metric_value_column=dataset.metric_value_column,
        direction=plan.relate_direction or "any",
    )


def build_relate_statement(query: ValidatedRelationship, dataset_id: uuid.UUID) -> Select:
    """Rank correlation between one target metric and EVERY other metric, over every matching row.

    A long-format dataset stores (entity, metric, value) triples, so the entity-by-metric matrix a
    correlation needs is one GROUP BY away — the narration path's standing claim that "each metric
    appears only once, so a correlation cannot be calculated" was simply false, and it was that
    false belief (not a missing number) that made every relationship question unanswerable.

    Spearman rather than Pearson, because these distributions are severely right-skewed: a handful
    of clinicians with 190 minutes of after-hours work would otherwise dominate a Pearson estimate
    of what "relates to" after-hours work. Ranks are tie-averaged
    (`rank + (size_of_tie_group - 1) / 2`), which matters here more than it usually would: many of
    these metrics are zero for most entities, and naive `rank()` would score those large tie
    blocks against each other in arbitrary order.
    """
    if query.wide_columns:
        joined = _wide_joined(query, dataset_id)
        return _rank_and_correlate(query, joined)

    entity_expr = _row_expr(query.entity_column)
    metric_expr = _row_expr(query.metric_name_column)
    value_expr = _row_expr(query.metric_value_column)

    per_entity = (
        select(
            entity_expr.label("entity"),
            metric_expr.label("metric"),
            func.avg(cast(value_expr, Float)).label("val"),
        )
        .where(
            StructuredDatasetRow.dataset_id == dataset_id,
            entity_expr.is_not(None),
            metric_expr.is_not(None),
            value_expr.op("~")(_NUMERIC_RE.pattern),
        )
        .group_by(entity_expr, metric_expr)
        .cte("per_entity")
    )

    target = (
        select(per_entity.c.entity, per_entity.c.val)
        .where(per_entity.c.metric == query.target_metric)
        .cte("target")
    )

    join_expr = per_entity.join(target, per_entity.c.entity == target.c.entity)
    selected = [
        per_entity.c.metric.label("metric"),
        per_entity.c.val.label("x"),
        target.c.val.label("y"),
    ]
    excluded = [query.target_metric]

    if query.control_metric:
        control = (
            select(per_entity.c.entity, per_entity.c.val)
            .where(per_entity.c.metric == query.control_metric)
            .cte("control")
        )
        # INNER join: an entity missing the control metric cannot contribute to a partial
        # correlation at all, and silently keeping it in the raw column while dropping it from the
        # partial one would make the two numbers describe different populations — which is
        # precisely the comparison the analyst is being asked to draw.
        join_expr = join_expr.join(control, per_entity.c.entity == control.c.entity)
        selected.append(control.c.val.label("z"))
        excluded.append(query.control_metric)

    joined = (
        select(*selected)
        .select_from(join_expr)
        .where(per_entity.c.metric.notin_(excluded))
        .cte("joined")
    )
    return _rank_and_correlate(query, joined)


def _wide_joined(query: "ValidatedRelationship", dataset_id: uuid.UUID):
    """The (metric, x, y[, z]) shape for a WIDE dataset, one arm per numeric column.

    A wide row already IS the entity, so there is no pivot and no per-entity averaging — the
    UNION ALL simply restates each numeric column as a labelled (metric, value) pair so the
    identical ranking and correlation logic can run over both formats."""
    target_expr = _row_expr(query.target_metric)
    numeric = _NUMERIC_RE.pattern
    arms = []
    for column in query.wide_columns:
        value_expr = _row_expr(column)
        cols = [
            literal(column).label("metric"),
            cast(value_expr, Float).label("x"),
            cast(target_expr, Float).label("y"),
        ]
        predicates = [
            StructuredDatasetRow.dataset_id == dataset_id,
            value_expr.op("~")(numeric),
            target_expr.op("~")(numeric),
        ]
        if query.control_metric:
            control_expr = _row_expr(query.control_metric)
            cols.append(cast(control_expr, Float).label("z"))
            predicates.append(control_expr.op("~")(numeric))
        arms.append(select(*cols).where(*predicates))
    return union_all(*arms).cte("joined")


def _rank_and_correlate(query: "ValidatedRelationship", joined):
    """Shared statistics for both formats: tie-averaged ranks, then Spearman per metric.

    Deliberately one implementation rather than two. The tie-averaging and the partial-correlation
    inputs are the parts most likely to be subtly wrong, and having wide and long share them means
    a single set of tests covers both."""

    def tie_averaged(col):
        """The first rank of the tie group plus half the group's extra members."""
        return func.rank().over(partition_by=joined.c.metric, order_by=col) + (
            func.count().over(partition_by=[joined.c.metric, col]) - 1
        ) / 2.0

    rank_cols = [
        joined.c.metric.label("metric"),
        tie_averaged(joined.c.x).label("rx"),
        tie_averaged(joined.c.y).label("ry"),
    ]
    if query.control_metric:
        rank_cols.append(tie_averaged(joined.c.z).label("rz"))
    ranked = select(*rank_cols).cte("ranked")

    outputs = [
        ranked.c.metric.label("metric"),
        func.corr(ranked.c.rx, ranked.c.ry).label("rho"),
        func.count().label("pairs"),
    ]
    if query.control_metric:
        # The three pairwise rank correlations the partial formula needs. Combining them is left
        # to Python (`format_relate_result`) rather than expressed as one enormous SQL expression:
        # the division has a degenerate case (a control perfectly correlated with either side)
        # that is far clearer to handle in code than as a nested NULLIF.
        outputs += [
            func.corr(ranked.c.rx, ranked.c.rz).label("rho_xz"),
            func.corr(ranked.c.ry, ranked.c.rz).label("rho_yz"),
        ]

    return (
        select(*outputs)
        .group_by(ranked.c.metric)
        .having(func.count() >= MIN_PAIRS_FOR_CORRELATION)
    )


async def relate_coverage(session, dataset: "StructuredDataset", entity_column: str, target_metric: str):
    """(entities reporting `target_metric`, entities in the dataset) — both counted in SQL.

    Separate round trip rather than another CTE in `build_relate_statement`: the correlation query
    is already three CTEs deep, and this pair of counts is needed even when the correlation returns
    nothing at all."""
    if not (dataset.metric_name_column and entity_column):
        # Wide format: the row is the entity, so "how many entities report the target" is just how
        # many rows carry a numeric value for it.
        base = StructuredDatasetRow.dataset_id == dataset.dataset_id
        target_expr = _row_expr(target_metric)
        target_n = await session.scalar(
            select(func.count()).where(base, target_expr.op("~")(_NUMERIC_RE.pattern))
        )
        total_n = await session.scalar(select(func.count()).where(base))
        return target_n, total_n

    entity_expr = _row_expr(entity_column)
    metric_expr = _row_expr(dataset.metric_name_column)
    base = StructuredDatasetRow.dataset_id == dataset.dataset_id
    target_n = await session.scalar(
        select(func.count(func.distinct(entity_expr))).where(base, metric_expr == target_metric)
    )
    total_n = await session.scalar(select(func.count(func.distinct(entity_expr))).where(base))
    return target_n, total_n


def format_relate_result(
    query: ValidatedRelationship,
    rows: list,
    *,
    target_entities: int | None = None,
    total_entities: int | None = None,
) -> str:
    """Deterministic, code-authored — every coefficient came straight out of Postgres."""
    found = []
    for row in rows:
        metric, rho, pairs = row[0], row[1], row[2]
        if rho is None or metric == query.target_metric:
            continue
        partial = None
        if query.control_metric and len(row) >= 5:
            partial = _partial_rho(rho, row[3], row[4])
        # Filtered on the RAW coefficient on purpose: a relationship that is strong on its own and
        # collapses once the control is partialled out is the single most informative line in this
        # whole answer, and filtering on the partial would delete exactly those rows.
        if abs(rho) < MIN_ABS_RHO:
            continue
        found.append((abs(rho), rho, metric, pairs, partial))

    # Attached to BOTH outcomes on purpose. "Nothing relates to X" is if anything the MORE
    # misleading of the two when X is only recorded for part of the population — it reads as a
    # settled negative finding about everyone, when it is a finding about whoever reports X.
    per = f" per `{query.entity_column}`" if query.entity_column else ""
    coverage = ""
    if target_entities and total_entities and target_entities < total_entities * LOW_COVERAGE_SHARE:
        label = query.entity_column or "row"
        coverage = (
            f"\n\n⚠️ **This describes a subpopulation.** Only {target_entities:,} of "
            f"{total_entities:,} `{label}` entries report "
            f"**{query.target_metric}** at all, so this analysis is conditional on being in that "
            f"group. Whoever the metric is not recorded for is missing from it entirely, and they "
            f"are unlikely to be a random sample."
        )

    if not found:
        return (
            f"Correlated **{query.target_metric}** against every other metric in this dataset, "
            f"per `{query.entity_column}`, and nothing reached a rank correlation of "
            f"{MIN_ABS_RHO:.1f} on at least {MIN_PAIRS_FOR_CORRELATION} shared entities. "
            f"That is a real result: on this evidence, nothing here moves with it."
        ) + coverage

    found.sort(reverse=True)
    shown = found[:MAX_RELATED_METRICS]

    if not query.control_metric:
        lines = [
            f"- **{metric}** — rho {rho:+.2f} ({'rises' if rho > 0 else 'falls'} with it), n={pairs}"
            for _, rho, metric, pairs, _ in shown
        ]
        return (
            f"**What moves with `{query.target_metric}`** — Spearman rank correlation{per}, "
            f"computed over every matching row against every other metric in the "
            f"dataset:\n\n"
            + "\n".join(lines)
            + coverage
            + "\n\nRank correlation, not Pearson, because these distributions are heavily skewed. "
            "These are *associations*, not causes: two metrics can move together because one "
            "drives the other, because something else drives both, or because both simply track "
            "how much work an entity does."
        )

    lines, survived, collapsed = [], 0, 0
    for _, rho, metric, pairs, partial in shown:
        if partial is None:
            lines.append(f"- **{metric}** — rho {rho:+.2f}, n={pairs} · *control undefined here*")
            continue
        verdict, marker = _confounding_verdict(rho, partial)
        if verdict == "survives":
            survived += 1
        elif verdict == "collapses":
            collapsed += 1
        lines.append(
            f"- **{metric}** — rho {rho:+.2f} → **{partial:+.2f}** once "
            f"`{query.control_metric}` is held constant, n={pairs} · {marker}"
        )

    return (
        f"**Does `{query.control_metric}` explain what moves with `{query.target_metric}`?** — "
        f"each relationship shown raw, then again with `{query.control_metric}` partialled out "
        f"(Spearman partial correlation{per}, over every entity reporting "
        f"all three):\n\n"
        + "\n".join(lines)
        + f"\n\n**Verdict: {survived} of {len(shown)} relationships survive the control, "
        f"{collapsed} largely collapse.** A relationship that holds up is not explained away by "
        f"`{query.control_metric}`; one that collapses was substantially that metric in disguise."
        + coverage
        + "\n\nControlling for one measured variable is not proof of a cause — it rules out "
        "exactly one alternative explanation, the one you named, and any number of others remain."
    )


PARTIAL_COLLAPSE_SHARE = 0.5
"""Below this share of its original strength, a relationship is reported as largely explained by
the control rather than merely weakened. Half is a judgement, stated in one place and applied
uniformly, rather than a threshold re-argued per answer."""


def _confounding_verdict(rho: float, partial: float) -> tuple[str, str]:
    if rho * partial <= 0:
        return "collapses", "**reverses or vanishes — was the control**"
    if abs(partial) < abs(rho) * PARTIAL_COLLAPSE_SHARE:
        return "collapses", "**largely explained by the control**"
    if abs(partial) < abs(rho) * 0.9:
        return "survives", "weakened but holds"
    return "survives", "essentially unchanged"


def _partial_rho(rho_xy, rho_xz, rho_yz) -> float | None:
    """Spearman partial correlation from the three pairwise rank correlations.

    Returns None where the formula is genuinely undefined — a control perfectly correlated with
    either side leaves nothing to partial out — rather than a number the denominator cannot
    support."""
    if rho_xy is None or rho_xz is None or rho_yz is None:
        return None
    denominator = math.sqrt(max(0.0, (1 - rho_xz**2) * (1 - rho_yz**2)))
    if denominator < 1e-9:
        return None
    value = (rho_xy - rho_xz * rho_yz) / denominator
    return max(-1.0, min(1.0, value))


# ---------------------------------------------------------------------------
# Proactive discovery — "give me the data, I'll find the signals that matter"
# ---------------------------------------------------------------------------

MIN_COVERAGE_FOR_DISCOVERY = 30
"""An entity count below this can't support a top-vs-bottom cohort contrast worth reporting."""

DISCOVERY_ANCHOR_METRICS = 6
"""How many metrics are used as cohort-defining anchors. Every metric is still SCANNED for
distribution warnings; this bounds only the (more expensive) contrast passes."""

MAX_SIGNALS_PER_ANCHOR = 2
"""How many signals in one discovery report may come from the same anchor metric. Without a cap,
effect-size ranking let one anchor supply every slot — six true findings that were six views of a
single relationship, presented as six independent leads."""

DISCOVERY_COHORT_SIZE = 30
MAX_ZERO_FRACTION_FOR_ANCHOR = 0.5
"""A metric more than half of whose observations are exactly zero is a coverage artefact, not a
performance dimension — anchoring a cohort on it splits "records this at all" from "doesn't"."""

MAX_SKEW_RATIO_TO_REPORT = 20.0
"""Above this the metric isn't skewed, it's zero-inflated (median ~0, a few large values), which
is a different fact and gets its own wording. Found live: an unbounded skew warning surfaced a
"12337x" ratio on a metric whose median was 0.0006 — technically true, analytically useless."""

SKEW_RATIO_TO_FLAG = 2.0
"""mean/median above this means the average materially misrepresents the typical case. Found live:
Pajama Time's mean (14.21) is 3.1x its median (4.55), so any summary quoting the mean overstates
the typical clinician's burden threefold — exactly the kind of thing a proactive report must say
before anyone builds a slide on it."""


def metric_family(metric: str) -> str:
    """Metrics in real exports are routinely families of near-siblings ("QuickActions Used per
    Message - Staff Message", "... - Patient Calls", "... - CC Charts"). Contrasting one sibling
    against another is a tautology dressed as a discovery — of course a clinician who uses one
    QuickAction uses others. The convention `Parent - Child` is common well beyond this dataset, so
    splitting on the first " - " is a general-enough family key without hardcoding any vocabulary."""
    return metric.split(" - ", 1)[0].strip() if " - " in metric else metric.strip()


class DistributionFact(BaseModel):
    metric: str
    n: int
    mean: float
    median: float
    stddev: float | None
    q1: float
    q3: float
    zero_fraction: float
    dispersion: float
    """Quartile coefficient of dispersion, (Q3-Q1)/(Q3+Q1) — bounded, robust, and unitless.

    Deliberately NOT stddev/mean, which was the first implementation and produced worthless
    discoveries live (2026-08-10): on metrics whose mean approaches zero that ratio explodes, so
    the anchor list filled up with near-empty niche sub-metrics and the resulting "signals" were
    all sparse-metric noise. It also completely missed the genuinely valuable relationship a human
    analyst found on the same data. A robust, bounded statistic keeps the ranking about how much
    entities actually DIFFER rather than how close to zero a metric happens to sit."""
    skew_ratio: float


def build_distribution_scan_statement(
    dataset_id: uuid.UUID, metric_name_column: str, metric_value_column: str
) -> Select:
    """One pass over the whole dataset producing n/mean/median/stddev for EVERY metric."""
    metric_expr = _row_expr(metric_name_column)
    value_expr = _row_expr(metric_value_column)
    numeric = cast(value_expr, Float)
    return (
        select(
            metric_expr.label("metric"),
            func.count().label("n"),
            func.avg(numeric).label("mean"),
            func.percentile_cont(0.5).within_group(numeric.asc()).label("median"),
            func.stddev_samp(numeric).label("stddev"),
            func.percentile_cont(0.25).within_group(numeric.asc()).label("q1"),
            func.percentile_cont(0.75).within_group(numeric.asc()).label("q3"),
            func.count().filter(numeric == 0).label("zeros"),
        )
        .where(
            StructuredDatasetRow.dataset_id == dataset_id,
            metric_expr.is_not(None),
            value_expr.op("~")(_NUMERIC_RE.pattern),
        )
        .group_by(metric_expr)
    )


def distribution_facts(rows: list, *, min_n: int = MIN_COVERAGE_FOR_DISCOVERY) -> list[DistributionFact]:
    facts = []
    for metric, n, mean, median, stddev, q1, q3, zeros in rows:
        if n < min_n or mean is None or median is None or q1 is None or q3 is None:
            continue
        if abs(mean) < 1e-9:
            continue
        spread = (q3 - q1) / (q3 + q1) if (q3 + q1) > 1e-9 else 0.0
        facts.append(
            DistributionFact(
                metric=metric, n=n, mean=mean, median=median, stddev=stddev,
                q1=q1, q3=q3, zero_fraction=(zeros / n) if n else 0.0,
                dispersion=max(0.0, min(1.0, spread)),
                skew_ratio=(abs(mean) / abs(median)) if abs(median) > 1e-9 else float("inf"),
            )
        )
    return facts


def pick_anchor_metrics(facts: list[DistributionFact], limit: int = DISCOVERY_ANCHOR_METRICS) -> list[str]:
    """Which metrics are worth splitting the population on. Signal lives where clinicians actually
    DIFFER, so this ranks by dispersion — a metric everyone scores identically on can't separate a
    high-performing cohort from anyone else, however important it sounds. Infinite/undefined
    dispersion is excluded rather than allowed to top the list."""
    usable = [
        f for f in facts
        # A metric most entities score zero on can't separate a high-performing cohort from anyone
        # else — it separates "recorded anything at all" from "didn't", which is a data-coverage
        # fact, not a performance signal.
        if f.dispersion and math.isfinite(f.dispersion) and f.zero_fraction <= MAX_ZERO_FRACTION_FOR_ANCHOR
        and f.median > 0
    ]
    usable.sort(key=lambda f: (-f.dispersion, f.metric))

    # One anchor per family: six near-identical siblings would produce six near-identical reports.
    picked: list[str] = []
    seen_families: set[str] = set()
    for f in usable:
        family = metric_family(f.metric)
        if family in seen_families:
            continue
        seen_families.add(family)
        picked.append(f.metric)
        if len(picked) >= limit:
            break
    return picked


class DiscoveredSignal(BaseModel):
    headline: str
    anchor_metric: str
    contrast_metric: str
    cohort_value: float
    rest_value: float
    relative_difference: float
    coverage: int
    direction: Literal["highest", "lowest"]


def signals_from_contrast(
    anchor_metric: str, direction: Literal["highest", "lowest"], cohort_size: int, rows: list,
    *, substantive_metrics: set[str] | None = None,
) -> list[DiscoveredSignal]:
    """Reuses the exact same coverage/materiality discipline `format_cohort_result` applies, so a
    proactively-surfaced signal is held to the same evidential bar as one an analyst asked for.
    Anything weaker than that bar is not a discovery, it's noise with a headline."""
    min_cohort_n = max(1, min(MIN_COHORT_ROWS_PER_METRIC, cohort_size),
                       math.ceil(cohort_size * MIN_COHORT_COVERAGE))
    out: list[DiscoveredSignal] = []
    anchor_family = metric_family(anchor_metric)
    for metric, cohort_avg, rest_avg, cohort_n, rest_n in rows:
        if metric == anchor_metric or cohort_avg is None or rest_avg is None:
            continue
        if metric_family(metric) == anchor_family:
            continue  # a sibling of the anchor — tautological, not a discovery
        if substantive_metrics is not None and metric not in substantive_metrics:
            # Same rule the anchors already obey, applied to the other side of the comparison.
            # Without it the ranking fills with near-zero baselines: 0.002 -> 0.038 scores as
            # "+1797%" and reads like the strongest finding in the dataset while both numbers sit
            # at noise level. Relative difference is only meaningful against a real baseline.
            continue
        if cohort_n < min_cohort_n or rest_n < min_cohort_n:
            continue
        if abs(rest_avg) < 1e-9:
            continue
        rel = (cohort_avg - rest_avg) / abs(rest_avg)
        if abs(rel) < MIN_RELATIVE_DIFFERENCE:
            continue
        out.append(DiscoveredSignal(
            headline=(
                f"Entities with the {direction} {anchor_metric} show "
                f"{abs(rel) * 100:.0f}% {'higher' if rel > 0 else 'lower'} {metric}"
            ),
            anchor_metric=anchor_metric, contrast_metric=metric,
            cohort_value=cohort_avg, rest_value=rest_avg,
            relative_difference=rel, coverage=cohort_n, direction=direction,
        ))
    out.sort(key=lambda s: -abs(s.relative_difference))
    return out


def format_discovery_report(
    dataset_name: str, entity_column: str, signals: list[DiscoveredSignal],
    facts: list[DistributionFact], total_entities: int, period_count: int,
    max_signals: int = 6,
) -> str:
    """Deterministic — every number is a real Postgres aggregate over every matching row. The
    report deliberately ends with limitations and a next investigation rather than conclusions:
    the product's claim is "I'll find the signals, prove what I can, tell you what I cannot prove,
    and show you what to investigate next", and the last two are not decoration."""
    lines = [
        f"## Signals worth investigating — {dataset_name}",
        "",
        f"Scanned **{len(facts)} metrics** across **{total_entities} {entity_column} entries**, "
        "computed over every row. Ranked by strength of difference, all well-covered.",
        "",
    ]

    seen: set[str] = set()
    per_anchor: dict[str, int] = {}
    shown = 0
    for s in signals:
        if s.contrast_metric in seen:
            continue  # the same contrast metric re-appearing under another anchor adds nothing
        # Cap how much of the report any one anchor can occupy. Ranking purely by effect size let
        # a single anchor supply all six signals live — six true statements that were six facets
        # of one story, where the reader believed they had six independent leads. Breadth is the
        # point of a proactive scan; depth on one anchor is what the analyst asks for next.
        if per_anchor.get(s.anchor_metric, 0) >= MAX_SIGNALS_PER_ANCHOR:
            continue
        per_anchor[s.anchor_metric] = per_anchor.get(s.anchor_metric, 0) + 1
        seen.add(s.contrast_metric)
        shown += 1
        lines.append(
            f"**{shown}. {s.contrast_metric}** — entities with the {s.direction} "
            f"*{s.anchor_metric}* average **{s.cohort_value:.4g}** vs **{s.rest_value:.4g}** for "
            f"everyone else (**{abs(s.relative_difference) * 100:.0f}% "
            f"{'higher' if s.relative_difference > 0 else 'lower'}**, n={s.coverage})."
        )
        lines.append("")
        if shown >= max_signals:
            break
    if not shown:
        lines += ["No difference between high and low performers cleared the coverage and "
                  "materiality bar on this dataset.", ""]

    skewed = sorted(
        (
            f for f in facts
            if math.isfinite(f.skew_ratio)
            and SKEW_RATIO_TO_FLAG <= f.skew_ratio <= MAX_SKEW_RATIO_TO_REPORT
            and f.median > 0
            and f.zero_fraction <= MAX_ZERO_FRACTION_FOR_ANCHOR
        ),
        key=lambda f: -f.skew_ratio,
    )[:3]
    if skewed:
        lines.append("### Distribution warnings")
        for f in skewed:
            lines.append(
                f"- **{f.metric}** is heavily right-skewed — mean **{f.mean:.4g}** vs median "
                f"**{f.median:.4g}** ({f.skew_ratio:.1f}x). Quoting the average overstates the "
                "typical case; report the median."
            )
        lines.append("")

    lines.append("### What this cannot establish")
    lines.append(
        "- These are **associations measured across the full dataset, not proven causes** — a "
        "difference here is a lead to test, not evidence that changing one metric moves the other."
    )
    if period_count < 2:
        lines.append(
            f"- Only **{period_count} reporting period** is loaded, so nothing here can show a "
            "trend, an improvement, or a before/after effect. Uploading a second period is the "
            "single highest-value action available."
        )
    lines.append("")
    if shown:
        top = next(s for s in signals if s.contrast_metric in seen)
        lines.append("### Recommended next investigation")
        lines.append(
            f"Compare **{top.contrast_metric}** against **{top.anchor_metric}** while controlling "
            "for workload and case mix, to check the association isn't explained by volume alone."
        )
        lines.append(
            "Then run a pre/post comparison across the loaded periods on the entities whose "
            "behaviour changed between them."
            if period_count >= 2 else
            "A second reporting period would then allow a pre/post comparison on the entities "
            "whose behaviour changed between them."
        )
    return "\n".join(lines)
