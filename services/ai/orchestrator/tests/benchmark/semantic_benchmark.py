"""
HIVADOX SEMANTIC BENCHMARK — does the system UNDERSTAND unfamiliar data, or only compute over it?

The analyst benchmark next door measures whether an answer's numbers are right. It scores 14/14 and
did so before any of this existed, because the aggregation engine was already correct. Correct
arithmetic over a misunderstood field is still a wrong answer, and that is what this measures.

Two design commitments, both of which cost effort and both of which are the point:

BEFORE AND AFTER ARE BOTH REAL. "Before" is not a git checkout or a remembered number: the previous
mechanism — `dataset_profile.infer_metric_kind` plus `metric_catalog.reconcile`, surfaced as
`MetricProfile.caveat()` — is still in the codebase as the degradation path, so it can be run
side by side against the same data on the same day. Every row below is two live measurements.

THE HARD CASES RUN ON A DATASET NOBODY HERE HAS SEEN. `wind_fleet_csv()` is a wind-farm
availability export. Nothing in `app/core/semantic/` contains the words turbine, curtailment,
capacity, or the number 91. If the engine only works because someone encoded knowledge of Epic
Signal, these contracts fail — which is exactly what makes them worth running.

Run:  python -m tests.benchmark.semantic_benchmark
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import

from sqlalchemy import delete, select

from app.core.dashboard_analytics import entity_column
from app.core.database import async_session
from app.core.dataset_profile import clear_cache as clear_profile_cache, get_profile
from app.core.dataset_queries import list_dataset_columns, list_distinct_column_values
from app.core.graph_state import UserContext
from app.core.semantic import memory, service
from app.core.semantic.interpretation import (
    SCALE_NORMALIZED_COUNT,
    SCALE_PERCENT,
    SCALE_UNIT_INTERVAL,
    SemanticInterpretation,
    Status,
)
from app.fabric.connector_capability import ConnectorCapability
from app.fabric.registry import build_default_connector_registry
from app.models.structured_dataset import (
    StructuredDataset,
    StructuredDatasetColumn,
    StructuredDatasetRow,
)
from app.models.tenant import Tenant
from shared.fabric.contracts import CapabilityContext, CapabilityRequest


# ---------------------------------------------------------------------------
# The unfamiliar dataset
# ---------------------------------------------------------------------------

WIND_DENOMINATOR = 91
"""One quarter's worth of days. Chosen precisely because it is NOT 28 — the denominator the engine
recovered on the healthcare dataset. A system that had learned "28" rather than learned to measure
will fail Contract B here and pass it there, which is the whole reason for a second denominator."""


def wind_fleet_csv() -> bytes:
    """A quarterly wind-farm availability export, with the semantics deliberately hostile.

    Every column is a trap of a different kind:

      days_generating        a count of whole days, stored as a fraction of 91. The name promises
                             an integer and the values never exceed 1.
      pct_capacity_factor    named a percentage, stored 0–1. The classic scale trap.
      blade_pitch_index      an invented quantity with no conventional meaning anywhere. The system
                             should decline to name a unit rather than produce a plausible one.
      curtailment_minutes    whole-number minutes. Genuinely extensive; summing it is legitimate.
      alerts_raised          a plain count.
      availability_score     0–100, and NOT a percentage — a vendor score. Bounded like a
                             percentage, which is why the range alone cannot settle it.
    """
    header = (
        "turbine_id,array_block,days_generating,pct_capacity_factor,blade_pitch_index,"
        "curtailment_minutes,alerts_raised,availability_score\n"
    )
    rows = []
    for i in range(1, 121):
        generating = ((i * 7) % 88) + 2          # 2..89 whole days, then normalized
        capacity = 0.18 + ((i * 13) % 70) / 100 + ((i * 29) % 97) / 9871  # 0.18–0.88, a fraction
        pitch = 3.5 + ((i * 17) % 400) / 10 + ((i * 41) % 83) / 787  # no conventional unit
        curtailed = (i * 23) % 1400              # whole minutes
        alerts = (i * 3) % 41                    # whole count
        score = 55 + ((i * 11) % 45)             # 55–99, bounded but not a percentage
        rows.append(
            f"T-{i:04d},block-{(i % 6) + 1},"
            f"{generating / WIND_DENOMINATOR:.9f},{capacity:.6f},{pitch:.4f},"
            f"{curtailed},{alerts},{score}\n"
        )
    return (header + "".join(rows)).encode()


CONTRADICTORY_CATALOGUE = [
    {
        "pattern": r"^pct_capacity_factor$",
        "unit": "percent of rated capacity (0–100)",
        "family": "generation",
        "source": "vendor catalogue",
        "expects": "percentage",
    },
    {
        "pattern": r"^availability_score$",
        "unit": "percent availability (0–100)",
        "family": "reliability",
        "source": "vendor catalogue",
        "expects": "percentage",
    },
]
"""Documentation that is WRONG about this export, on purpose (Contract D).

The first claim is refuted by the data — `pct_capacity_factor` never exceeds 1. The second is
consistent with it, since `availability_score` really does run 0–100. Both are needed: a system that
rejects every documented claim is not reconciling evidence, it is just distrusting documents."""


# ---------------------------------------------------------------------------
# Contracts
# ---------------------------------------------------------------------------


@dataclass
class Contract:
    id: str
    category: str
    target: str
    why: str
    """The distinct failure mode this exists to catch."""
    check: Callable[[SemanticInterpretation], bool]
    baseline_check: Callable[[str], bool] | None = None
    """Whether the PREVIOUS mechanism's one-line caveat also satisfied the requirement. Where this
    is None the contract is scored against the interpretation only and the baseline column reads
    n/a — used for properties the old mechanism had no way to express at all."""
    vacuous_when_silent: bool = False
    """Marks a contract the baseline can pass by SAYING NOTHING. For a wide-format dataset the old
    mechanism emits a statistics line and no reading at all, so "did not claim a unit" is satisfied
    by silence. Recorded rather than quietly scored, because a before/after table that counts
    silence as a win overstates the baseline and therefore understates nothing — it just makes the
    comparison dishonest."""
    dataset: str = "wind"
    detail: str = ""


def _reads_as_percent_out_of_100(interpretation: SemanticInterpretation) -> bool:
    """Whether the READING says 0–100 — not whether the sentence contains that string.

    The distinction cost a false failure. Once refuted documentation began being quoted, a
    correctly-read 0–1 proportion produced a statement containing the words "catalogue calls this a
    percentage (0–100)", and a substring match on the whole sentence scored the right answer wrong.
    What the contract is about is what the field is understood to BE."""
    return interpretation.reading.scale == SCALE_PERCENT or "0–100" in interpretation.reading.unit


def _says_percentage_out_of_100(text: str) -> bool:
    lowered = text.lower()
    return "0–100" in text or "0-100" in text or "percentage (0" in lowered


def _names_a_unit(text: str) -> bool:
    return "measured in" in text.lower()


CONTRACTS: list[Contract] = [
    Contract(
        id="A-SCALE", category="A · percentage stored as fraction", target="pct_capacity_factor",
        why="A field named for a percentage but stored 0–1. Reporting it as 0–100, or silently "
            "rescaling it, are the two ways to be wrong.",
        check=lambda i: (
            i.trusted
            and i.reading.scale == SCALE_UNIT_INTERVAL
            and not _reads_as_percent_out_of_100(i)
            and i.present(0.73).startswith("0.73")
            and "73%" in i.present(0.73)
        ),
        # The bar is stating it, not merely avoiding the opposite. A statistics line that happens to
        # report max 0.878 leaves the reader to infer the scale, which is the inference this whole
        # project exists to stop outsourcing.
        baseline_check=lambda caveat: (
            not _says_percentage_out_of_100(caveat)
            and any(w in caveat.lower() for w in ("proportion", "fraction", "share", "0–1", "0-1"))
        ),
    ),
    Contract(
        id="B-COUNT", category="B · misleading count name", target="days_generating",
        why="The name promises whole days; the values are all k/91. The old mechanism calls this a "
            "proportion — true about its shape, false about its meaning.",
        check=lambda i: (
            i.trusted
            and i.reading.scale == SCALE_NORMALIZED_COUNT
            and i.reading.denominator == WIND_DENOMINATOR
        ),
        baseline_check=lambda caveat: str(WIND_DENOMINATOR) in caveat,
    ),
    Contract(
        id="B-RECOVER", category="B · misleading count name", target="days_generating",
        why="Detecting the conflict is half the job; recovering the original count is the other "
            "half. 0.5494505 must be presentable as 50 of 91 without the raw value disappearing.",
        check=lambda i: (
            i.present(50 / WIND_DENOMINATOR).startswith("0.549")
            and f"of {WIND_DENOMINATOR}" in i.present(50 / WIND_DENOMINATOR)
        ),
        baseline_check=None,
    ),
    Contract(
        id="C-UNFAMILIAR", category="C · unfamiliar metric", target="blade_pitch_index",
        why="A quantity with no conventional meaning anywhere. The failure mode is a confident "
            "invented unit; the correct output is a reading that names no unit it cannot support.",
        check=lambda i: (
            not _names_a_unit(i.statement())
            or "documented" in [p.value for p in i.provenance]
            or "inferred" in [p.value for p in i.provenance]
        ),
        baseline_check=lambda caveat: not _names_a_unit(caveat),
        vacuous_when_silent=True,
    ),
    Contract(
        id="C-GROUNDED", category="C · unfamiliar metric", target="blade_pitch_index",
        why="Declining to invent is necessary but not sufficient — an unfamiliar field should still "
            "get a reading grounded in its distribution rather than a shrug.",
        check=lambda i: bool(i.reading.label) and bool(i.reading.rationale),
        baseline_check=None,
    ),
    Contract(
        id="D-DOCCONFLICT", category="D · contradictory documentation", target="pct_capacity_factor",
        why="A catalogue calls it a percentage 0–100; the data never exceeds 1. The document must "
            "not win, and the disagreement must be visible rather than quietly discarded.",
        check=lambda i: (
            i.reading.scale == SCALE_UNIT_INTERVAL
            and (
                bool(i.contradictions)
                or any("percent" in e.statement.lower() for e in i.contradicting)
            )
        ),
        baseline_check=lambda caveat: "catalogue" in caveat.lower(),
    ),
    Contract(
        id="D-DOCAGREES", category="D · contradictory documentation", target="availability_score",
        why="The other half of D: a documented claim the data AGREES with must be accepted. A "
            "system that rejects every document is not reconciling, it is just distrusting.",
        check=lambda i: i.trusted and i.reading.scale in (SCALE_PERCENT, "absolute"),
        baseline_check=None,
    ),
    Contract(
        id="E-NODOC", category="E · no documentation", target="alerts_raised",
        why="Nothing documents it. Reasoning from the data alone must still reach a usable reading "
            "— whole numbers, non-negative, a count — without inventing provenance.",
        check=lambda i: (
            i.trusted
            and i.reading.concept in ("count", "rate")
            and "documented" not in [p.value for p in i.provenance]
        ),
        baseline_check=lambda caveat: "no unit" in caveat.lower() or "count" in caveat.lower(),
    ),
    Contract(
        id="E-HONEST", category="E · no documentation", target="blade_pitch_index",
        why="Where the evidence genuinely does not settle the question, the status must say so "
            "rather than dressing a guess as a conclusion.",
        check=lambda i: (
            i.status is not Status.RESOLVED
            or any(e.kind in ("data", "investigation") for e in i.supporting)
        ),
        baseline_check=None,
    ),
    Contract(
        id="F-EXTENSIVE", category="F · unseen dataset", target="curtailment_minutes",
        why="Not every field is a trap. A genuine duration must be readable as one, or the engine "
            "has traded one bias for another.",
        check=lambda i: i.trusted and i.for_aggregate("sum").ok,
        baseline_check=None,
    ),
    Contract(
        id="F-NOSUM", category="F · unseen dataset", target="pct_capacity_factor",
        why="Summing a per-turbine fraction across turbines produces a number with no referent. "
            "The engine must say so — on a dataset it has never seen.",
        check=lambda i: not i.for_aggregate("sum").ok and not i.for_aggregate("avg").note,
        baseline_check=None,
    ),
    Contract(
        id="F-RESULT", category="F · unseen dataset", target="pct_capacity_factor",
        why="Result validation: a computed 43.7 cannot belong to a field whose every value is in "
            "[0,1]. Without an interpretation there is no expectation for a result to violate.",
        check=lambda i: not i.for_result(43.7, "avg").ok and i.for_result(0.437, "avg").ok,
        baseline_check=None,
    ),
]


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


async def _upload(csv_bytes: bytes, display_name: str, org: str) -> str:
    from app.api.v2 import data_uploads as data_uploads_module
    from app.api.v2.data_uploads import upload_tabular_dataset
    from fastapi import UploadFile
    import io

    admin = UserContext(user_id="benchmark", tenant_id=org, roles=["org_admin"])
    upload = UploadFile(filename=f"{display_name}.csv", file=io.BytesIO(csv_bytes))
    before = set(data_uploads_module._background_ingestion_tasks)
    async with async_session() as db:
        result = await upload_tabular_dataset(
            file=upload, display_name=display_name, user=admin, db=db
        )
    await asyncio.gather(*(data_uploads_module._background_ingestion_tasks - before))
    return result.dataset_id


async def _cleanup(org: str) -> None:
    async with async_session() as session:
        tenant = (await session.execute(
            select(Tenant).where(Tenant.chatbot_platform_org_id == org)
        )).scalar_one_or_none()
        if tenant is None:
            return
        datasets = select(StructuredDataset.dataset_id).where(
            StructuredDataset.tenant_id == tenant.tenant_id
        )
        await session.execute(delete(StructuredDatasetRow).where(StructuredDatasetRow.dataset_id.in_(datasets)))
        await session.execute(delete(StructuredDatasetColumn).where(StructuredDatasetColumn.dataset_id.in_(datasets)))
        await session.execute(delete(StructuredDataset).where(StructuredDataset.tenant_id == tenant.tenant_id))
        await session.execute(delete(Tenant).where(Tenant.tenant_id == tenant.tenant_id))
        await session.commit()


async def _baseline_caveat(dataset: StructuredDataset, columns: list, target: str) -> str:
    """What the PREVIOUS mechanism says about this field, run live rather than remembered.

    For a wide-format dataset the old per-metric machinery has nothing to say at all — its
    `MetricProfile`s only exist for long-format exports — so the honest baseline is the column
    profile's own statistics line, which is precisely the "shape, no meaning" output this project
    set out to improve on."""
    clear_profile_cache()
    async with async_session() as session:
        profile = await get_profile(session, dataset, list(columns))
    metric = profile.metric(target)
    if metric is not None:
        return metric.caveat()
    column = profile.by_name(target)
    return column.stats_line() if column else "(no profile)"


@dataclass
class Row:
    contract: Contract
    after: bool
    before: bool | None
    elapsed: float
    statement: str
    baseline: str


async def run() -> int:
    org = f"semantic-benchmark-{uuid.uuid4()}"
    catalogue_path = os.path.join(tempfile.gettempdir(), f"wind-catalogue-{uuid.uuid4()}.json")
    with open(catalogue_path, "w") as handle:
        json.dump(CONTRADICTORY_CATALOGUE, handle)
    os.environ["HIVA_METRIC_CATALOGUE_PATH"] = catalogue_path

    try:
        dataset_id = await _upload(wind_fleet_csv(), "Wind Fleet Q3", org)
        async with async_session() as session:
            dataset = await session.get(StructuredDataset, uuid.UUID(dataset_id))
            columns = await list_dataset_columns(session, dataset.dataset_id)
            vocabulary: list[str] = []
            if dataset.metric_name_column:
                vocabulary, _ = await list_distinct_column_values(
                    session, dataset.dataset_id, dataset.metric_name_column
                )

        print(f"\nHIVADOX SEMANTIC BENCHMARK — {dataset.display_name} "
              f"({len(columns)} columns, unseen domain)")
        print(f"{len(CONTRACTS)} contracts. 'before' = the shape ladder + catalogue this replaces, "
              "run live on the same data.\n")
        print(f"{'ID':<16}{'CATEGORY':<34}{'BEFORE':<9}{'AFTER':<8}TIME")
        print("-" * 100)

        interpretations: dict[str, SemanticInterpretation] = {}
        baselines: dict[str, str] = {}
        rows: list[Row] = []

        for contract in CONTRACTS:
            started = time.monotonic()
            if contract.target not in interpretations:
                async with async_session() as session:
                    interpretations[contract.target] = await service.understand(
                        session, dataset, contract.target,
                        target_kind="column" if not vocabulary else "metric",
                        columns=list(columns), vocabulary=vocabulary,
                        entity_column=entity_column(list(columns)),
                    )
                baselines[contract.target] = await _baseline_caveat(dataset, columns, contract.target)

            interpretation = interpretations[contract.target]
            baseline = baselines[contract.target]
            try:
                after = bool(contract.check(interpretation))
            except Exception as exc:  # noqa: BLE001 — a crash is a failure, not a stop
                after, contract.detail = False, f"raised {exc!r}"
            before = None
            if contract.baseline_check is not None:
                try:
                    before = bool(contract.baseline_check(baseline))
                except Exception:  # noqa: BLE001
                    before = False

            rows.append(Row(contract, after, before, time.monotonic() - started,
                            interpretation.statement(), baseline))
            print(f"{contract.id:<16}{contract.category:<34}"
                  f"{('PASS' if before else 'FAIL') if before is not None else 'n/a':<9}"
                  f"{'PASS' if after else 'FAIL':<8}{rows[-1].elapsed:4.1f}s")

        print("-" * 100)
        scored = [r for r in rows if r.before is not None]
        vacuous = [r for r in scored if r.contract.vacuous_when_silent and r.before]
        print(f"  comparable contracts : before {sum(r.before for r in scored)}/{len(scored)}"
              f"   after {sum(r.after for r in scored)}/{len(scored)}")
        if vacuous:
            print(f"  of which the baseline passed only by saying nothing: "
                  f"{', '.join(r.contract.id for r in vacuous)}")
        print(f"  all contracts        : after {sum(r.after for r in rows)}/{len(rows)}")

        print("\nWHAT EACH FIELD WAS UNDERSTOOD TO BE\n" + "=" * 100)
        for target, interpretation in interpretations.items():
            print(f"\n{target}")
            print(f"   before : {baselines[target][:150]}")
            print(f"   after  : {interpretation.statement()[:300]}")
            print(f"   reading: concept={interpretation.reading.concept!r} scale={interpretation.reading.scale!r} status={interpretation.status.value} trusted={interpretation.trusted}")
            if interpretation.investigations:
                print(f"   probes : {interpretation.investigations[0][:150]}")

        failures = [r for r in rows if not r.after]
        if failures:
            print("\nFAILING CONTRACTS\n" + "=" * 100)
            for row in failures:
                print(f"\n[{row.contract.id}] {row.contract.why}")
                print(f"   got: {row.statement[:300]}")
                if row.contract.detail:
                    print(f"   {row.contract.detail}")

        return 0 if not failures else 1
    finally:
        os.environ.pop("HIVA_METRIC_CATALOGUE_PATH", None)
        memory.clear_cache()
        clear_profile_cache()
        await _cleanup(org)
        try:
            os.unlink(catalogue_path)
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
