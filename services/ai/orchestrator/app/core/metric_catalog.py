"""
A metric catalogue: what a named measure actually is, and — crucially — whether the dataset agrees.

`dataset_profile.MetricProfile` can tell you a metric's SHAPE from its own numbers (proportion,
count, continuous) but never its UNIT, because a long-format export records none. That gap is what
produced "192.61 hours" for a metric measured in minutes. Shape is derivable; units are not. They
have to come from outside the data.

So this module is two things, deliberately separated:

  * a MECHANISM — pattern-to-definition rules, loadable from a file, entirely domain-agnostic; and
  * a CATALOGUE — one particular vendor's definitions, which is DATA, not code, and can be
    replaced wholesale without touching the engine.

The part worth the effort is `reconcile`. A catalogue is an outside claim about the data, and an
outside claim can be wrong — about this export, this version, this configuration. Applying one
unchecked would recreate the original defect with better provenance: a confident unit that happens
to be false. Both of the obvious mappings in the seeded catalogue were in fact refuted by the real
data on first run:

  * `Percentage of Time in System - Ambulatory` is named a percentage and observed 0–0.98. It is a
    proportion. A catalogue rule saying "percentage, 0–100" is wrong for this export.
  * `Days with Appointments` reads as a count of days and is observed 0.04–0.79. It is a fraction.

Neither would have been caught by reading the catalogue, the metric name, or the prompt. Both are
caught by comparing the claim to the distribution. So a definition is applied only when the numbers
support it; when they contradict it, the conflict is recorded and the metric keeps its honest
"unit not recorded" rather than inheriting a plausible lie.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Iterable

logger = logging.getLogger("hiva.core.metric_catalog")

if TYPE_CHECKING:
    from app.core.dataset_profile import MetricProfile

# Where a real vendor export is dropped in. Absent by default: the seeded rules below cover the
# families a caller described, and anything richer belongs in a file the customer owns rather than
# in this repository.
CATALOGUE_PATH_ENV = "HIVA_METRIC_CATALOGUE_PATH"

SOURCE_VENDOR = "vendor catalogue"
SOURCE_DERIVED = "derived from the metric's own name"
SOURCE_OBSERVED = "inferred from the data"


@dataclass(frozen=True)
class MetricDefinition:
    """One rule mapping a metric-name pattern to what that metric measures.

    `unit` is prose, not an enum, because it is displayed rather than computed with — "minutes per
    day" and "minutes per 8 scheduled hours" are different facts a reader needs to see, and
    flattening them into a shared token would lose exactly the distinction that makes a
    cross-clinician comparison valid or invalid.
    """

    pattern: str
    unit: str
    family: str
    source: str = SOURCE_VENDOR
    expects: str = ""
    """The shape the unit implies — "proportion", "percentage", "non_negative", or "" for no claim.
    This is what `reconcile` checks the observed distribution against."""

    def matches(self, metric_name: str) -> bool:
        return re.search(self.pattern, metric_name, re.IGNORECASE) is not None


# --- The catalogue (DATA) -------------------------------------------------------------------
#
# Seeded from an operator-supplied description of Epic Signal's measurement families. That source
# described EIGHT families in prose and was explicit that units are "typical" and that "exact
# denominator depends on the Signal metric" — while this dataset carries 385 distinct metric names.
# The rules below therefore cover only what that source actually supports, hedges are preserved,
# and everything else is deliberately left undefined rather than extrapolated. A metric with no
# rule keeps saying "unit not recorded", which is true, instead of acquiring a guess.
_SEED_CATALOGUE: tuple[MetricDefinition, ...] = (
    # Time — the family the "192.61 hours" defect lived in.
    MetricDefinition(
        pattern=r"^Pajama Time$|work outside work",
        unit="minutes per 8 scheduled hours",
        family="after-hours time",
        expects="non_negative",
    ),
    MetricDefinition(
        pattern=r"^Time Outside (of )?Scheduled Hours$",
        unit="minutes per 8 scheduled hours",
        family="after-hours time",
        source=SOURCE_DERIVED,
        expects="non_negative",
    ),
    MetricDefinition(
        pattern=r"^Time in .+ per Day$|^Time in .+ per Day - ",
        unit="minutes per day",
        family="EHR time",
        expects="non_negative",
    ),
    MetricDefinition(
        pattern=r"^Time in .+ per Appointment$",
        unit="minutes per appointment",
        family="EHR time",
        expects="non_negative",
    ),
    MetricDefinition(
        pattern=r"^Time in .+ per Note$",
        unit="minutes per note",
        family="documentation time",
        expects="non_negative",
    ),
    # Counts and rates. No integrality is claimed: these are per-clinician averages over a
    # reporting period, so "Appointments per Day" is legitimately 6.5.
    MetricDefinition(
        pattern=r"^Appointments per Day$",
        unit="appointments per day",
        family="workload",
        expects="non_negative",
    ),
    MetricDefinition(
        pattern=r" per Day$",
        unit="events per day",
        family="activity rate",
        source=SOURCE_DERIVED,
        expects="non_negative",
    ),
    MetricDefinition(
        pattern=r" per Message$",
        unit="uses per message",
        family="personalisation",
        source=SOURCE_DERIVED,
        expects="non_negative",
    ),
    MetricDefinition(
        pattern=r" per Appointment$",
        unit="events per appointment",
        family="activity rate",
        source=SOURCE_DERIVED,
        expects="non_negative",
    ),
    # Shares. The operator source lists these as "Percentage (%)", but see this module's docstring:
    # in this export they are recorded 0–1, and `reconcile` is what discovers that rather than the
    # rule asserting it. `expects="proportion"` states the claim so it can be checked and refused.
    MetricDefinition(
        pattern=r"^Percentage of |Percentage$",
        unit="share of total",
        family="rate",
        expects="proportion",
    ),
    MetricDefinition(
        pattern=r"^Note Composition Method by Author - ",
        unit="share of notes composed this way",
        family="rate",
        source=SOURCE_DERIVED,
        expects="proportion",
    ),
)


@dataclass(frozen=True)
class Reconciliation:
    """A definition, checked against what the data actually looks like."""

    definition: MetricDefinition | None
    agrees: bool
    conflict: str = ""

    @property
    def usable(self) -> bool:
        return self.definition is not None and self.agrees


def load_catalogue(path: str | Path | None = None) -> tuple[MetricDefinition, ...]:
    """The seed rules, plus any supplied by a real vendor export.

    File format is a JSON list of objects with `pattern`/`unit`/`family` and optional
    `source`/`expects`. Loaded rules take precedence (they are checked first), so a customer's own
    authoritative catalogue overrides anything seeded here without editing code. A malformed file
    is logged and skipped rather than failing ingestion — a bad catalogue must not cost you the
    dataset.
    """
    if path is None:
        return _SEED_CATALOGUE

    try:
        raw = json.loads(Path(path).read_text())
        loaded = tuple(
            MetricDefinition(
                pattern=entry["pattern"],
                unit=entry["unit"],
                family=entry.get("family", ""),
                source=entry.get("source", SOURCE_VENDOR),
                expects=entry.get("expects", ""),
            )
            for entry in raw
        )
    except Exception as exc:  # noqa: BLE001 — a bad catalogue degrades to the seed, never a failure
        logger.warning("Metric catalogue at %s could not be loaded (%s); using seed rules.", path, exc)
        return _SEED_CATALOGUE

    logger.info("Loaded %d metric definitions from %s.", len(loaded), path)
    return loaded + _SEED_CATALOGUE


def resolve(metric_name: str, catalogue: Iterable[MetricDefinition] | None = None) -> MetricDefinition | None:
    """First matching rule wins, so more specific patterns must precede general ones."""
    for definition in catalogue if catalogue is not None else _SEED_CATALOGUE:
        if definition.matches(metric_name):
            return definition
    return None


def reconcile(
    profile: "MetricProfile", catalogue: Iterable[MetricDefinition] | None = None
) -> Reconciliation:
    """Check a catalogue's claim about this metric against the metric's real distribution.

    Refusing a contradicted definition is the whole point. A unit applied because a document said
    so, over data that says otherwise, is worse than no unit at all: it is the original defect with
    a citation attached.
    """
    definition = resolve(profile.name, catalogue)
    if definition is None:
        return Reconciliation(None, agrees=False)

    if definition.expects == "proportion" and profile.maximum > 1.0:
        return Reconciliation(
            definition, agrees=False,
            conflict=(
                f"catalogue calls this a proportion, but values reach {profile.maximum:.6g}"
            ),
        )
    if definition.expects == "percentage" and profile.maximum <= 1.0:
        return Reconciliation(
            definition, agrees=False,
            conflict=(
                f"catalogue calls this a percentage (0–100), but values never exceed "
                f"{profile.maximum:.6g} — it is recorded as a proportion here"
            ),
        )
    if definition.expects == "non_negative" and profile.minimum < 0:
        return Reconciliation(
            definition, agrees=False,
            conflict=f"catalogue implies a non-negative quantity, but values reach {profile.minimum:.6g}",
        )

    return Reconciliation(definition, agrees=True)
