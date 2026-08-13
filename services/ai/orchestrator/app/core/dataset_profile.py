"""
Value-level profile of an uploaded dataset — what is actually *in* each column, not merely what
each column is called.

Exists because a schema without values is an invitation to invent them. `fetch_schema()` used to
return column names, inferred types, and PHI classifications and nothing else; asked "what does
this dataset measure?", a model handed `Metric (string)` and `Service Area (string)` has no
grounding whatsoever and fills the vacuum with plausible-sounding illustrations — "e.g. Medication
Reconciliation", "e.g. North Campus" — for a dataset whose real metric vocabulary is entirely
different and whose Service Area has exactly one value. Confidently wrong descriptions of a
dataset the caller cannot independently check are worse than an admission of ignorance, so the
remedy is grounding rather than a prompt telling the model to behave.

Data-agnostic by construction: nothing here knows about clinicians, specialties, or healthcare.
The only structural distinctions it draws are ones the dataset itself declares — which column
holds metric *names* (`metric_name_column`) and which holds their *values* — plus the inferred
type and the PHI classification already stored per column.

PHI posture: values are disclosed only for columns classified `non_identifying`. Identifier
columns (direct or provider) are summarised by cardinality alone. Their stored form is already a
pseudonymous token, so listing them would leak no name — but it would hand back a ready-made
linkage key and serves no analytical purpose, so the profile withholds them and says that it did.
"""

from __future__ import annotations

import logging
import os
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import Numeric, func, literal_column, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metric_catalog import CATALOGUE_PATH_ENV, load_catalogue, reconcile
from app.core.phi_taxonomy import is_safe_grouping_column
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn, StructuredDatasetRow

logger = logging.getLogger("hiva.core.dataset_profile")

# How many distinct values a plain dimension column may enumerate before the profile switches to
# "top N by frequency, and here is how many there really are". Large enough that a genuine
# categorical (a role, a status, a type) is listed in full; small enough that a high-cardinality
# column cannot flood a prompt.
MAX_VALUES_PER_COLUMN = 50

# The declared metric-name column gets a far larger budget: in a long-format dataset it is not a
# dimension but the dataset's entire measure vocabulary, and "which metrics exist?" is the single
# most common analytical question asked of one. Truncating it is what made a 385-metric dataset
# look like it had a dozen.
MAX_METRIC_NAMES = 400

# Above this many distinct values a column is treated as continuous/free-form: enumerating it
# would be noise, so the profile reports cardinality (and, when numeric, real statistics) instead.
CONTINUOUS_CARDINALITY = 500

_NUMERIC_TYPES = frozenset({"int", "integer", "float", "number", "numeric", "decimal"})

# Datasets are immutable once ingested, so a profile computed for a dataset_id stays true for the
# life of the process. Bounded so a long-lived worker profiling many datasets cannot grow without
# limit.
_CACHE_MAX_ENTRIES = 32
_cache: OrderedDict[str, "DatasetProfile"] = OrderedDict()


@dataclass(frozen=True)
class NumericSummary:
    minimum: float
    maximum: float
    mean: float
    median: float
    zero_count: int
    non_numeric_count: int


@dataclass(frozen=True)
class ColumnProfile:
    name: str
    inferred_type: str
    classification: str
    distinct_count: int
    blank_count: int
    values: tuple[str, ...] = ()
    values_truncated: bool = False
    withheld_reason: str = ""
    numeric: NumericSummary | None = None

    def stats_line(self) -> str:
        """Cardinality, completeness and (when numeric) real statistics — no value enumeration.

        Kept separate from `describe()` so a caller that already emits `values` structurally does
        not pay for the same 385 metric names twice.
        """
        parts = [f"{self.distinct_count} distinct"]
        if self.blank_count:
            parts.append(f"{self.blank_count} blank")
        if self.numeric is not None:
            n = self.numeric
            parts.append(
                f"min {_num(n.minimum)}, median {_num(n.median)}, mean {_num(n.mean)}, "
                f"max {_num(n.maximum)}"
            )
            if n.zero_count:
                parts.append(f"{n.zero_count} rows are exactly 0")
            if n.non_numeric_count:
                parts.append(f"{n.non_numeric_count} rows are not numeric")
        if not self.values and self.withheld_reason:
            parts.append(self.withheld_reason)
        return "; ".join(parts)

    def describe(self) -> str:
        """One line of grounding, written for a reader that has never seen this dataset."""
        line = self.stats_line()
        if not self.values:
            return line
        label = (
            f"top {len(self.values)} of {self.distinct_count} by frequency"
            if self.values_truncated
            else "values"
        )
        return f"{line}; {label}: {', '.join(self.values)}"


@dataclass(frozen=True)
class MetricProfile:
    """What one metric of a long-format dataset actually measures, inferred from its own values.

    A long-format `Value` column holds hundreds of incommensurable quantities — minutes, counts,
    proportions, character lengths — with nothing anywhere recording which is which. The
    `structured_dataset_columns.unit` field exists for this and is empty on every column of every
    dataset seen so far, and it is the wrong granularity regardless: the unit belongs to the
    metric, not to the column the metric's numbers happen to share.

    The consequence is not subtle. Asked about a metric whose values run 0–192.61, answers called
    it "192.61 hours" and "≈49.7 hours of after-hours work" — confident, specific, and unfounded,
    because nothing in the dataset says the unit is hours (it is minutes per day). No instruction
    fixes that: the model is filling a hole, not disobeying. Only supplying the missing fact does.

    `kind` is deliberately a shape, not a unit. It is derived from the numbers themselves, so it
    holds for any domain — a proportion is a proportion whether it measures note composition or
    machine uptime. What it cannot do is name the unit, and it says so rather than guessing.
    """

    name: str
    count: int
    minimum: float
    maximum: float
    median: float
    kind: str
    unit: str = ""
    """The real unit, when a metric catalogue supplied one AND the data agreed with it. Empty
    otherwise — including when a catalogue offered a unit the distribution contradicted."""
    unit_source: str = ""
    unit_conflict: str = ""
    """Why a catalogue's claim was refused, when it was. Kept rather than discarded: a catalogue
    that disagrees with the data is itself a finding worth surfacing to whoever maintains it."""

    def describe(self) -> str:
        return (
            f"{self.name}: {self.kind}, {_num(self.minimum)}–{_num(self.maximum)} "
            f"(median {_num(self.median)}, n={self.count})"
        )

    def caveat(self) -> str:
        """What this number is, in one sentence — a real unit when one is known and verified,
        an explicit absence when not. Never a guess."""
        if self.unit:
            note = f"`{self.name}` is measured in **{self.unit}** ({self.unit_source})."
            if self.unit_conflict:
                note += f" Note: {self.unit_conflict}."
            return note
        if self.kind in (KIND_PROPORTION, KIND_PERCENTAGE):
            shape = f"`{self.name}` is a {self.kind}; it carries no unit."
            # A refused catalogue claim must surface here too — returning early on shape alone
            # silently dropped exactly the disagreement this design exists to expose.
            return f"{shape} (A metric catalogue proposed one, but {self.unit_conflict}.)" \
                if self.unit_conflict else shape
        base = (
            f"This dataset records no unit for `{self.name}` — its values run "
            f"{_num(self.minimum)}–{_num(self.maximum)}. Report the number as-is rather than "
            "naming a unit it does not state."
        )
        if self.unit_conflict:
            base += f" (A metric catalogue proposed one, but {self.unit_conflict}.)"
        return base


KIND_PROPORTION = "proportion (0–1)"
KIND_PERCENTAGE = "percentage (0–100)"
KIND_COUNT = "whole-number count"
KIND_CONSTANT = "constant"
KIND_CONTINUOUS = "continuous measure, unit not recorded"


def infer_metric_kind(name: str, minimum: float, maximum: float, all_integral: bool) -> str:
    """Classify a metric by the shape of its own values — never by matching its name to a domain.

    Name is consulted for one thing only: telling a 0–100 percentage from a 0–100 count, which the
    numbers alone genuinely cannot distinguish.
    """
    if minimum == maximum:
        return KIND_CONSTANT
    if 0.0 <= minimum and maximum <= 1.0:
        return KIND_PROPORTION
    if 0.0 <= minimum <= maximum <= 100.0 and "percent" in name.lower():
        return KIND_PERCENTAGE
    if all_integral and minimum >= 0:
        return KIND_COUNT
    return KIND_CONTINUOUS


@dataclass(frozen=True)
class DatasetProfile:
    dataset_id: str
    row_count: int
    columns: tuple[ColumnProfile, ...] = ()
    metric_name_column: str | None = None
    metric_value_column: str | None = None
    metrics: tuple[MetricProfile, ...] = ()

    def metric(self, name: str) -> MetricProfile | None:
        for profile in self.metrics:
            if profile.name == name:
                return profile
        return None

    def by_name(self, name: str) -> ColumnProfile | None:
        for column in self.columns:
            if column.name == name:
                return column
        return None

    @property
    def metric_names(self) -> tuple[str, ...]:
        if not self.metric_name_column:
            return ()
        profile = self.by_name(self.metric_name_column)
        return profile.values if profile else ()


def _num(value: float) -> str:
    """Compact, honest number formatting — no trailing `.0` on whole numbers, no false precision."""
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return f"{value:.4g}"


def _is_numeric(inferred_type: str) -> bool:
    return inferred_type.strip().lower() in _NUMERIC_TYPES


def _value_budget(column_name: str, dataset: StructuredDataset) -> int:
    if dataset.metric_name_column and column_name == dataset.metric_name_column:
        return MAX_METRIC_NAMES
    return MAX_VALUES_PER_COLUMN


def _discloses_values(column: StructuredDatasetColumn) -> tuple[bool, str]:
    """Whether this column's actual values may appear in a profile, and why not when they may not.

    Defers to `is_safe_grouping_column` rather than re-deciding: "safe to show a caller as-is" is
    exactly the question that helper already answers for the dashboard's dimension picker, and two
    independent answers to one PHI question is how the stricter of them eventually gets forgotten.
    Fail-closed follows for free — the `unclassified` fallback is refused there, so a classification
    gap can never become a disclosure here.
    """
    if is_safe_grouping_column(column.classification, column.transform_strategy):
        return True, ""
    return False, f"values withheld ({column.classification})"


async def _column_cardinality(session: AsyncSession, dataset_id) -> dict[str, tuple[int, int]]:
    """One pass over the dataset returning {column: (distinct_count, blank_count)}.

    A single `jsonb_each_text` scan rather than one query per column: on a six-figure row count the
    difference is one sequential read instead of fifteen.
    """
    pair = func.jsonb_each_text(StructuredDatasetRow.row_data).table_valued(
        "key", "value", joins_implicitly=False
    ).alias("kv")
    key = literal_column("kv.key")
    value = literal_column("kv.value")
    stmt = (
        select(
            key.label("name"),
            func.count(func.distinct(value)).label("distinct_count"),
            func.count().filter((value.is_(None)) | (value == "")).label("blank_count"),
        )
        .select_from(StructuredDatasetRow)
        .join(pair, text("true"))
        .where(StructuredDatasetRow.dataset_id == dataset_id)
        .group_by(key)
    )
    rows = (await session.execute(stmt)).all()
    return {row.name: (int(row.distinct_count), int(row.blank_count)) for row in rows}


async def _column_values(
    session: AsyncSession, dataset_id, column_name: str, limit: int
) -> list[str]:
    """The column's most frequent distinct values, commonest first.

    Frequency order rather than alphabetical so that a truncated list is the *representative* part
    of the column rather than whatever happens to sort first.
    """
    value = StructuredDatasetRow.row_data[column_name].astext
    stmt = (
        select(value.label("value"))
        .where(StructuredDatasetRow.dataset_id == dataset_id, value.isnot(None), value != "")
        .group_by(value)
        .order_by(func.count().desc(), value.asc())
        .limit(limit)
    )
    return [row.value for row in (await session.execute(stmt)).all()]


async def _numeric_summary(
    session: AsyncSession, dataset_id, column_name: str
) -> NumericSummary | None:
    """Real statistics over the column, computed by Postgres over every row.

    Non-numeric text in a numeric-inferred column is counted rather than allowed to abort the
    query — a single stray value must not cost the caller the whole profile.
    """
    raw = StructuredDatasetRow.row_data[column_name].astext
    numeric = func.nullif(raw, "")
    # `~` against a numeric literal pattern, so a stray non-numeric string is skipped, not cast.
    looks_numeric = numeric.op("~")(r"^-?\d+(\.\d+)?([eE][-+]?\d+)?$")
    numeric_value = func.cast(numeric, Numeric)
    stmt = select(
        func.min(numeric_value).filter(looks_numeric),
        func.max(numeric_value).filter(looks_numeric),
        func.avg(numeric_value).filter(looks_numeric),
        func.percentile_cont(0.5).within_group(numeric_value.asc()).filter(looks_numeric),
        func.count().filter(looks_numeric & (numeric_value == 0)),
        func.count().filter(~looks_numeric | numeric.is_(None)),
    ).where(StructuredDatasetRow.dataset_id == dataset_id)
    row = (await session.execute(stmt)).one_or_none()
    if row is None or row[0] is None:
        return None
    return NumericSummary(
        minimum=float(row[0]),
        maximum=float(row[1]),
        mean=float(row[2]),
        median=float(row[3]) if row[3] is not None else float(row[2]),
        zero_count=int(row[4] or 0),
        non_numeric_count=int(row[5] or 0),
    )


async def _metric_profiles(
    session: AsyncSession, dataset: StructuredDataset
) -> tuple[MetricProfile, ...]:
    """One grouped pass over the value column, giving every metric its own real distribution.

    Measured at ~0.1s for 385 metrics across 151k rows, so this is cheap enough to compute with the
    rest of the profile rather than being a separate opt-in step nobody remembers to run.
    """
    name_column, value_column = dataset.metric_name_column, dataset.metric_value_column
    if not name_column or not value_column:
        return ()

    metric_expr = StructuredDatasetRow.row_data[name_column].astext
    raw = func.nullif(StructuredDatasetRow.row_data[value_column].astext, "")
    numeric = func.cast(raw, Numeric)
    stmt = (
        select(
            metric_expr.label("name"),
            func.count().label("count"),
            func.min(numeric).label("minimum"),
            func.max(numeric).label("maximum"),
            func.percentile_cont(0.5).within_group(numeric.asc()).label("median"),
            func.bool_and(numeric == func.trunc(numeric)).label("all_integral"),
        )
        .where(
            StructuredDatasetRow.dataset_id == dataset.dataset_id,
            metric_expr.isnot(None),
            raw.op("~")(r"^-?\d+(\.\d+)?([eE][-+]?\d+)?$"),
        )
        .group_by(metric_expr)
    )
    rows = (await session.execute(stmt)).all()
    catalogue = load_catalogue(os.environ.get(CATALOGUE_PATH_ENV))
    return tuple(
        _with_unit(MetricProfile(
            name=row.name,
            count=int(row.count),
            minimum=float(row.minimum),
            maximum=float(row.maximum),
            median=float(row.median) if row.median is not None else float(row.minimum),
            kind=infer_metric_kind(row.name, float(row.minimum), float(row.maximum), bool(row.all_integral)),
        ), catalogue)
        for row in rows
        if row.minimum is not None and row.maximum is not None
    )


def _with_unit(profile: MetricProfile, catalogue) -> MetricProfile:
    """Attach a catalogue unit only when the data agrees with it — see `metric_catalog.reconcile`."""
    checked = reconcile(profile, catalogue)
    if checked.usable:
        return replace(
            profile, unit=checked.definition.unit, unit_source=checked.definition.source
        )
    if checked.definition is not None and checked.conflict:
        logger.info("Metric catalogue refused for %r: %s", profile.name, checked.conflict)
        return replace(profile, unit_conflict=checked.conflict)
    return profile


async def build_profile(
    session: AsyncSession,
    dataset: StructuredDataset,
    columns: list[StructuredDatasetColumn],
) -> DatasetProfile:
    """Profile every column of `dataset`, disclosing values only where classification permits."""
    dataset_id = dataset.dataset_id
    cardinality = await _column_cardinality(session, dataset_id)

    profiles: list[ColumnProfile] = []
    for column in columns:
        distinct_count, blank_count = cardinality.get(column.column_name, (0, 0))
        disclose, withheld_reason = _discloses_values(column)

        numeric: NumericSummary | None = None
        if _is_numeric(column.inferred_type) and disclose:
            numeric = await _numeric_summary(session, dataset_id, column.column_name)

        values: tuple[str, ...] = ()
        truncated = False
        # A continuous or free-form column is described by its statistics, not by an excerpt of it.
        enumerable = disclose and distinct_count and distinct_count <= CONTINUOUS_CARDINALITY
        if enumerable:
            budget = _value_budget(column.column_name, dataset)
            fetched = await _column_values(session, dataset_id, column.column_name, budget)
            values = tuple(fetched)
            truncated = distinct_count > len(values)

        profiles.append(
            ColumnProfile(
                name=column.column_name,
                inferred_type=column.inferred_type,
                classification=column.classification,
                distinct_count=distinct_count,
                blank_count=blank_count,
                values=values,
                values_truncated=truncated,
                withheld_reason="" if disclose else withheld_reason,
                numeric=numeric,
            )
        )

    return DatasetProfile(
        dataset_id=str(dataset_id),
        row_count=dataset.row_count or 0,
        columns=tuple(profiles),
        metric_name_column=dataset.metric_name_column,
        metric_value_column=dataset.metric_value_column,
        metrics=await _metric_profiles(session, dataset),
    )


async def get_profile(
    session: AsyncSession,
    dataset: StructuredDataset,
    columns: list[StructuredDatasetColumn],
) -> DatasetProfile:
    """Cached `build_profile`. Safe because an ingested dataset's rows are never mutated."""
    key = str(dataset.dataset_id)
    cached = _cache.get(key)
    if cached is not None:
        _cache.move_to_end(key)
        return cached

    profile = await build_profile(session, dataset, columns)
    _cache[key] = profile
    _cache.move_to_end(key)
    while len(_cache) > _CACHE_MAX_ENTRIES:
        _cache.popitem(last=False)
    return profile


def clear_cache() -> None:
    """For tests, and for the ingestion path if a dataset is ever re-profiled in place."""
    _cache.clear()


def field_payloads(profile: DatasetProfile) -> list[dict[str, Any]]:
    """The profile rendered as `SchemaField`-shaped dicts, for `fetch_schema()` to return."""
    payloads: list[dict[str, Any]] = []
    for column in profile.columns:
        payload: dict[str, Any] = {
            "name": column.name,
            "type": column.inferred_type,
            "description": column.classification,
            "distinct_count": column.distinct_count,
            "profile": column.stats_line(),
        }
        if column.values:
            payload["values"] = list(column.values)
            payload["values_truncated"] = column.values_truncated
        payloads.append(payload)
    return payloads


def dataset_description(profile: DatasetProfile, dataset: StructuredDataset) -> str:
    """Entity-level description carrying the facts that shape every downstream analysis.

    The reporting-period count is stated explicitly because a single-period dataset silently
    invalidates every trend, before/after, and change-over-time question that could be asked of
    it, and nothing else in the schema makes that visible.
    """
    parts = [f"Uploaded dataset ({dataset.source_filename}), {profile.row_count} rows."]
    if profile.metric_name_column and profile.metric_value_column:
        metric_column = profile.by_name(profile.metric_name_column)
        count = metric_column.distinct_count if metric_column else 0
        parts.append(
            f"Long format: each row is one entity-metric pair, with the measure named in "
            f"{profile.metric_name_column!r} ({count} distinct metrics) and its number in "
            f"{profile.metric_value_column!r}."
        )
    return " ".join(parts)
