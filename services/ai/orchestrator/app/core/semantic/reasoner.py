"""
The semantic reasoner: OBSERVE → INTERPRET → HYPOTHESIZE → INVESTIGATE → RECONCILE.

The division of labour is the point of the whole design. The MODEL supplies what only a model has —
knowledge of what English words mean, of measurement conventions, of how data is usually encoded,
and the ability to hold several readings at once and weigh them. The DATABASE supplies fact. The
code in this module supplies neither: it assembles evidence, runs the probes the model asks for,
and then referees the model's conclusion against the numbers it is a conclusion about.

That last step is not decoration. A model asked to interpret a field will produce a confident,
fluent, plausible reading whether or not the data supports one, and the failure is invisible in the
output. So `SemanticInterpretation.settled()` runs after every call, and a reading the distribution
refutes cannot be returned as `resolved` no matter how the model labelled it. The same discipline
`metric_catalog.reconcile` applied to one vendor claim, applied to the reasoner itself.

Cost discipline, in the order it applies:

  1. deterministic evidence — always, ~10ms, no model;
  2. one model call over that evidence;
  3. probes ONLY when the model says the evidence is insufficient, capped at MAX_ROUNDS;
  4. the result is cached in-process and persisted, so a dataset's semantics are derived once and
     reused by every later question, including in other worker processes.

A question about one metric interprets one metric. Nothing here interprets a dataset eagerly — a
385-metric export would be 385 model calls to answer a question that needs one.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.semantic import probes
from app.core.semantic.evidence import EvidenceBundle, gather
from app.core.semantic.interpretation import (
    EVIDENCE_INVESTIGATION,
    SCALE_NORMALIZED_COUNT,
    Contradiction,
    EvidenceItem,
    Provenance,
    Reading,
    SemanticInterpretation,
    Status,
)
from app.models.structured_dataset import StructuredDataset, StructuredDatasetColumn
from app.providers.task_types import TaskType

logger = logging.getLogger("hiva.core.semantic.reasoner")

MAX_ROUNDS = 2
"""Investigation rounds a single interpretation may request. Two is not arbitrary: round one tests
the hypothesis the evidence suggests, round two tests what round one turned up. Beyond that the
model is not converging and the honest output is `uncertain`, which costs nothing and says
something true."""

MAX_PROBES_PER_ROUND = 3

SEMANTIC_SYSTEM_PROMPT = """\
You are a semantic reasoning engine for an analytics system. Your job is to work out what a field \
in an unfamiliar dataset actually MEANS, so that later computation over it is correct.

You are not labelling. You are reasoning under uncertainty, and you are allowed — expected — to \
conclude that the evidence does not settle the question.

HOW TO THINK

1. A NAME IS EVIDENCE, NOT A DEFINITION. Whoever named the field was describing what they measured, \
   usually accurately. They were not describing how it is stored. A field named for a count of \
   whole things is frequently stored normalized; a field named "percentage" is frequently stored \
   0-1. Take the name seriously as a statement of intent and never as a statement of encoding.

2. A STORAGE TYPE IS NOT A SEMANTIC TYPE. "float" tells you nothing about meaning. Neither does \
   "string". Do not reason from the physical type.

3. THE DATA IS THE ONLY AUTHORITY ON WHAT THE VALUES ARE. Ranges, quantiles, how many values are \
   whole numbers, how many sit exactly at a bound — these are facts. Any reading you propose must \
   be consistent with them. A reading that implies values in [0,1] is simply false if the data \
   reaches 43.7, however well the name fits.

4. DOCUMENTATION IS A CLAIM ABOUT THE DATA, AND CLAIMS CAN BE WRONG. A catalogue may describe a \
   different version, a different configuration, or a different export than the one in front of \
   you. When documentation and distribution disagree, the distribution wins for THIS dataset, and \
   the disagreement is itself a finding worth reporting.

5. USE WHAT YOU KNOW. Your general knowledge of statistics, measurement conventions, units, \
   business and domain vocabulary is exactly what is needed here — apply it. But ground every \
   conclusion in the evidence in front of you rather than in what a field with this name usually \
   means elsewhere. General knowledge generates hypotheses; evidence selects among them.

6. INVESTIGATE INSTEAD OF GUESSING. If the evidence is ambiguous and a tool could settle it, use \
   the tool. Guessing when an answer was obtainable is the worst outcome available to you.

7. HOLD ALTERNATIVES. When more than one reading survives the evidence, say so and rank them. \
   Collapsing to one reading you cannot justify destroys information the reader needs.

8. NAME CONTRADICTIONS EXPLICITLY. If the name says one thing and the numbers say another, that is \
   the single most important thing you have found. Report it. Then try to resolve it — often both \
   are right and the field is a familiar quantity in an unfamiliar encoding. If you cannot resolve \
   it, say "unresolved". That is a real answer.

9. NEVER INVENT A UNIT. If nothing in the evidence establishes what a number is measured in, the \
   correct output is that no unit is established. A plausible unit stated confidently is worse \
   than no unit at all, because it cannot be checked.

10. RAW VALUES ARE SACRED. You are describing what values mean. You never propose changing them. \
    If a value is 0.79 and means 79%%, it is still 0.79.

TOOLS

Ask for a tool when — and only when — the evidence you have cannot settle a question you have. \
Each request costs a round trip; you get at most %(max_rounds)d rounds.

  value_examples   {"limit": 25}              the most frequent raw values, verbatim. The decimal
                                              expansion of a number often reveals its denominator.
  test_denominator {}                         searches for the smallest N such that nearly every
                                              value is an exact multiple of 1/N. This is how you
                                              tell a genuine proportion from a count stored as a
                                              fraction of a fixed total.
  histogram        {"bins": 10}               bucket counts. Separates a smooth spread from a mass
                                              at zero from a bimodal flag.
  related_field    {"name": "<field>"}        the distribution of another field, to read this one
                                              in the context of its family.
  compare_fields   {"other": "<field>"}       pairs both fields per entity: correlation and the
                                              ratio between them. Use it to TEST a claimed
                                              relationship, e.g. that this field is another one
                                              normalized.
  breakdown        {"column": "<dimension>"}  this field averaged across a dimension.

RESPOND WITH ONE JSON OBJECT, NO PROSE, NO CODE FENCES.

To investigate:
{"investigate": [{"tool": "test_denominator", "args": {}}], "why": "<what you expect to learn>"}

To conclude:
{"interpretation": {
  "reading": {
    "label": "<what this field is, in a short noun phrase a human would recognise>",
    "concept": "<proportion|percentage|rate|ratio|count|duration|currency|score|category|identifier|unknown, or your own word if none fits>",
    "unit": "<the unit, e.g. 'minutes per day'. EMPTY STRING if no evidence establishes one.>",
    "scale": "<unit_interval if stored 0-1 | percent if stored 0-100 | normalized_count if stored as a count divided by a fixed denominator | absolute | unknown>",
    "denominator": <the divisor, ONLY when scale is normalized_count AND a probe measured it; otherwise null>,
    "confidence": <0.0-1.0>,
    "rationale": "<one or two sentences: which evidence decided it>"
  },
  "alternatives": [{"label": "...", "concept": "...", "unit": "", "scale": "...", "confidence": 0.2, "rationale": "why it is still live"}],
  "supporting":    [{"kind": "name|data|documentation|investigation|knowledge", "statement": "..."}],
  "contradicting": [{"kind": "name|data|documentation|investigation|knowledge", "statement": "..."}],
  "contradictions": [{"between": ["name", "data"], "description": "<the tension>", "resolution": "<how it resolves, or empty string if it does not>"}],
  "status": "resolved|probable|uncertain|unresolved",
  "revision": "<if you are overturning a previous conclusion, what changed your mind; otherwise empty>"
}}

status means: resolved = the evidence converges and nothing live contradicts it. probable = one \
reading is clearly best but the evidence is thin or some tension remains. uncertain = several \
readings remain genuinely live. unresolved = a contradiction you could not settle.
""" % {"max_rounds": MAX_ROUNDS}


async def interpret(
    session: AsyncSession,
    dataset: StructuredDataset,
    target: str,
    *,
    target_kind: str = "metric",
    columns: list[StructuredDatasetColumn] | None = None,
    vocabulary: list[str] | None = None,
    entity_column: str | None = None,
    dataset_context: str = "",
    question: str = "",
    prior: SemanticInterpretation | None = None,
    router: Any = None,
) -> SemanticInterpretation:
    """Interpret one target. Never raises — a failed interpretation degrades to `uncertain` with
    the observed shape intact, and every caller is written to work with that."""
    started = time.monotonic()
    bundle = await gather(
        session, dataset, target,
        target_kind=target_kind, columns=columns, vocabulary=vocabulary,
        entity_column=entity_column, dataset_context=dataset_context, question=question,
        prior=prior.statement() if prior else "",
    )
    if bundle.observed.count == 0:
        return _empty(dataset, target, target_kind, bundle, "no numeric values to interpret")

    if router is None:
        from app.providers.model_router import get_model_router
        router = get_model_router()

    transcript: list[str] = []
    # Seeded with whatever the evidence layer already measured on its own initiative, so those
    # results count as real investigation for provenance purposes — which they are.
    findings: list[probes.ProbeResult] = list(bundle.auto_findings)
    calls = 0
    retried = False

    for _ in range(MAX_ROUNDS + 2):  # +1 for the investigation rounds, +1 for one unusable-output retry
        raw = await _ask(router, bundle, transcript)
        calls += 1
        if raw is None:
            # A provider error used to return here immediately while merely-unparseable output got
            # a retry — backwards, since a transport failure is the MORE transient of the two.
            # Measured on a 40-metric cold pass over a real DHIS2 export: 4 metrics came back with
            # no reading at all, every one of them recoverable on the next attempt. They are never
            # persisted (a failure must not be cached as knowledge), so the cost of not retrying was
            # paid again by whoever asked next.
            if not retried:
                logger.info("Semantic reasoner call failed for %r; retrying once.", target)
                retried = True
                continue
            return _empty(dataset, target, target_kind, bundle, "the reasoner was unavailable")

        parsed = _parse(raw)
        if parsed is None:
            # Seen live: the provider returned a completely EMPTY completion for one target, then
            # the correct interpretation for the same target moments later. An empty body is a
            # transport hiccup rather than a considered refusal, and falling straight through cost
            # a metric its reading for the whole turn. One retry, then the honest failure.
            if not retried:
                logger.info("Semantic reasoner returned unusable output for %r; retrying once.", target)
                retried = True
                continue
            logger.warning("Semantic reasoner returned unparseable output for %r: %.200s", target, raw)
            return _empty(dataset, target, target_kind, bundle, "the reasoner's output was unusable")

        requested = parsed.get("investigate")
        if requested and not parsed.get("interpretation"):
            results = await _investigate(
                session, dataset, target, requested,
                target_kind=target_kind, vocabulary=vocabulary, columns=columns,
                entity_column=entity_column,
            )
            findings.extend(results)
            transcript.append(
                "You asked to investigate"
                + (f" ({parsed.get('why')})" if parsed.get("why") else "")
                + ". Results:\n"
                + "\n".join(f"  {r.line()}" for r in results)
            )
            continue

        interpretation = _build(
            dataset, target, target_kind, bundle, parsed.get("interpretation") or {}, findings,
            model=getattr(router, "model_name", ""),
        )
        if prior is not None and _differs(prior, interpretation):
            reason = str((parsed.get("interpretation") or {}).get("revision") or "").strip()
            interpretation = prior.revised_to(
                interpretation, reason or _what_changed(prior, interpretation)
            )
        logger.info(
            "Interpreted %r in %.2fs (%d model call(s), %d probe(s)): %s [%s]",
            target, time.monotonic() - started, calls, len(findings),
            interpretation.reading.label or "<none>", interpretation.status.value,
        )
        return interpretation

    # Rounds exhausted with the model still asking for tools rather than concluding.
    return _empty(
        dataset, target, target_kind, bundle,
        "the reasoner kept investigating without reaching a conclusion", findings=findings,
    )


# --- the model call -------------------------------------------------------------------------


async def _ask(router: Any, bundle: EvidenceBundle, transcript: list[str]) -> str | None:
    prompt = bundle.as_prompt_context()
    if transcript:
        prompt += "\n\nINVESTIGATION SO FAR:\n" + "\n".join(transcript)
        prompt += (
            "\n\nYou may investigate once more, or conclude. Prefer concluding if the evidence now "
            "supports a reading."
        )
    try:
        return await router.generate(
            prompt,
            task=TaskType.REASONING,
            system_prompt=SEMANTIC_SYSTEM_PROMPT,
            temperature=0.0,
        )
    except Exception as exc:  # noqa: BLE001 — degrade, never fail a user's question on this
        logger.warning("Semantic reasoner call failed: %r", exc)
        return None


_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)


def _parse(raw: str) -> dict[str, Any] | None:
    """Tolerant JSON extraction. The model is asked for a bare object and usually gives one; a code
    fence or a stray sentence around it is a formatting slip, not a reason to discard a good
    interpretation."""
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?|\n?```$", "", text).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        match = _JSON_BLOCK.search(text)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
    return parsed if isinstance(parsed, dict) else None


async def _investigate(
    session: AsyncSession, dataset: StructuredDataset, target: str, requested: Any, **kwargs: Any,
) -> list[probes.ProbeResult]:
    results: list[probes.ProbeResult] = []
    if not isinstance(requested, list):
        return results
    for item in requested[:MAX_PROBES_PER_ROUND]:
        if not isinstance(item, dict):
            continue
        tool = str(item.get("tool", "")).strip()
        args = item.get("args") if isinstance(item.get("args"), dict) else {}
        results.append(await probes.run_probe(session, dataset, target, tool, args, **kwargs))
    return results


# --- assembling the interpretation ----------------------------------------------------------


def _reading(raw: Any) -> Reading:
    if not isinstance(raw, dict):
        return Reading(label="")
    denominator = raw.get("denominator")
    try:
        denominator = float(denominator) if denominator is not None else None
    except (TypeError, ValueError):
        denominator = None
    try:
        confidence = max(0.0, min(1.0, float(raw.get("confidence", 0.0) or 0.0)))
    except (TypeError, ValueError):
        confidence = 0.0
    return Reading(
        label=str(raw.get("label", "")).strip(),
        concept=str(raw.get("concept", "unknown")).strip().lower() or "unknown",
        unit=str(raw.get("unit", "")).strip(),
        scale=str(raw.get("scale", "unknown")).strip().lower() or "unknown",
        denominator=denominator,
        confidence=confidence,
        rationale=str(raw.get("rationale", "")).strip(),
    )


def _items(raw: Any) -> tuple[EvidenceItem, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(
        EvidenceItem(
            kind=str(i.get("kind", "")).strip() or "knowledge",
            statement=str(i.get("statement", "")).strip(),
        )
        for i in raw
        if isinstance(i, dict) and str(i.get("statement", "")).strip()
    )


def _contradictions(raw: Any) -> tuple[Contradiction, ...]:
    if not isinstance(raw, list):
        return ()
    out: list[Contradiction] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        between = item.get("between")
        pair = (
            (str(between[0]), str(between[1]))
            if isinstance(between, list) and len(between) >= 2
            else ("evidence", "evidence")
        )
        description = str(item.get("description", "")).strip()
        if description:
            out.append(Contradiction(
                between=pair, description=description,
                resolution=str(item.get("resolution", "")).strip(),
            ))
    return tuple(out)


def _provenance(
    reading: Reading, bundle: EvidenceBundle, supporting: tuple[EvidenceItem, ...],
    findings: list[probes.ProbeResult],
) -> tuple[Provenance, ...]:
    """Derived from what actually happened, not from what the model says happened.

    A model will cheerfully report that a reading is "documented" when no documentation was
    supplied. Provenance is the field a reader uses to decide how much to trust a sentence, so it
    is computed from the evidence that was really present and the probes that really ran."""
    out: list[Provenance] = []
    kinds = {i.kind for i in supporting}
    # Two routes to DOCUMENTED, because relying on the model to cite its sources under-credited
    # readings that were plainly documented. `Pajama Time` has a catalogue entry giving exactly the
    # unit the reading returned, and the sentence still read "inferred, with no documentation to
    # check it against" — false, and false in the direction that makes a good reading look weak.
    #
    # The second route is objective: documentation existed, and `check_documentation` confirmed the
    # distribution agrees with it. That is a stronger warrant than the model saying so.
    verdict = bundle.documentation_verdict
    reconciled = verdict is not None and getattr(verdict, "agrees", False)
    documented = bool(bundle.documentation) and ("documentation" in kinds or reconciled)
    if documented:
        out.append(Provenance.DOCUMENTED)
    if "data" in kinds or bundle.observed.count:
        out.append(Provenance.OBSERVED)
    if findings:
        out.append(Provenance.INVESTIGATED)

    # A UNIT is the one part of a reading the data can never establish on its own. A distribution
    # can show that values are bounded, granular, non-negative; it cannot show that they are
    # degrees, minutes, or dollars. So a named unit with no documentation behind it came from the
    # model's own knowledge, and the sentence a reader sees must say so.
    #
    # This was measured, not anticipated: on an invented field called `blade_pitch_index` the
    # reading came back "measured in degrees — supported by its own distribution and confirmed by
    # investigation". Blade pitch really is measured in degrees, so the answer was good; the
    # PROVENANCE was false, and provenance is what a reader uses to decide how far to trust it.
    if reading.unit and not documented:
        out.append(Provenance.INFERRED)
    if not out or (len(out) == 1 and out[0] is Provenance.OBSERVED and "data" not in kinds):
        out.append(Provenance.INFERRED)
    return tuple(dict.fromkeys(out))


def _build(
    dataset: StructuredDataset, target: str, target_kind: str, bundle: EvidenceBundle,
    raw: dict[str, Any], findings: list[probes.ProbeResult], *, model: str = "",
) -> SemanticInterpretation:
    reading = _reading(raw.get("reading"))
    supporting = _items(raw.get("supporting"))
    alternatives = tuple(
        r for r in (_reading(a) for a in raw.get("alternatives") or []) if r.label
    )
    status = _status(raw.get("status"))

    investigation_evidence = tuple(
        EvidenceItem(kind=EVIDENCE_INVESTIGATION, statement=f.finding, source=f.tool)
        for f in findings
    )
    measured = _denominator_disagreement(reading, findings)
    documented = _documentation_verdict(bundle)
    interpretation = SemanticInterpretation(
        dataset_id=str(dataset.dataset_id),
        target=target,
        target_kind=target_kind,
        reading=reading,
        alternatives=alternatives,
        supporting=(*supporting, *investigation_evidence),
        contradicting=_items(raw.get("contradicting")) + measured,
        contradictions=_contradictions(raw.get("contradictions")) + tuple(
            Contradiction(between=("proposed denominator", "measured granularity"), description=m.statement)
            for m in measured
        ) + documented,
        status=status,
        provenance=_provenance(reading, bundle, supporting, findings),
        investigations=tuple(f.line() for f in findings),
        observed=bundle.observed,
        model=model,
    )
    # The referee. Runs unconditionally, after every model call, on every path.
    return interpretation.settled()


def _documentation_verdict(bundle: EvidenceBundle) -> tuple[Contradiction, ...]:
    """A refuted catalogue claim, recorded as a RESOLVED contradiction.

    Resolved, not open — the data settles it, so this must not push the interpretation to
    `unresolved` and make a correctly-read field look doubtful. What it must do is make the
    disagreement visible. Left to the model this vanished: given a catalogue calling the field a
    0–100 percentage over values that never exceed 1, it read the field correctly as a proportion
    and said nothing at all about the document it had just overruled.

    That silence is the failure. Anyone maintaining that catalogue needs to know it is wrong about
    this export, and a system that quietly routes around bad documentation leaves it bad forever.
    """
    verdict = bundle.documentation_verdict
    if verdict is None or verdict.agrees or not getattr(verdict, "conflict", ""):
        return ()
    return (Contradiction(
        between=("documentation", "observed distribution"),
        description=verdict.conflict,
        resolution="the observed values decide it for this dataset; the documented claim is not "
                   "applied here and should be checked against this export",
    ),)


def _denominator_disagreement(
    reading: Reading, findings: list[probes.ProbeResult]
) -> tuple[EvidenceItem, ...]:
    """Check a claimed denominator against the one actually measured.

    A denominator is the strongest claim a reading can make — it asserts that every value is a whole
    multiple of 1/N, which converts a fraction back into a count and changes how the number is
    displayed. It is also the claim a model is most tempted to produce from a glance at a minimum
    value, which is a coincidence away from being wrong. `test_denominator` scans up to 500 distinct
    values; three summary statistics do not. So a claim that disagrees with the scan is recorded as
    a contradiction, which makes the interpretation unresolved and stops the display transform.
    """
    if reading.scale != SCALE_NORMALIZED_COUNT or not reading.denominator:
        return ()
    scan = next((f for f in findings if f.tool == "test_denominator" and f.data is not None), None)
    if scan is None:
        return (EvidenceItem(
            kind=EVIDENCE_INVESTIGATION,
            statement=f"the reading claims a denominator of {reading.denominator:g}, but no "
                      "measurement of the data's granularity backs it up",
            source="deterministic re-check",
        ),)
    measured = scan.data.get("denominator")
    if measured is None:
        return (EvidenceItem(
            kind=EVIDENCE_INVESTIGATION,
            statement=f"the reading claims a denominator of {reading.denominator:g}, but scanning "
                      "the distinct values found no common denominator at all",
            source="test_denominator",
        ),)
    if abs(float(measured) - float(reading.denominator)) > 1e-9:
        return (EvidenceItem(
            kind=EVIDENCE_INVESTIGATION,
            statement=f"the reading claims a denominator of {reading.denominator:g}, but the "
                      f"measured granularity is 1/{measured:g}",
            source="test_denominator",
        ),)
    return ()


def _status(raw: Any) -> Status:
    try:
        return Status(str(raw).strip().lower())
    except ValueError:
        return Status.UNCERTAIN


def _differs(prior: SemanticInterpretation, current: SemanticInterpretation) -> bool:
    return (
        prior.reading.label != current.reading.label
        or prior.reading.scale != current.reading.scale
        or prior.reading.unit != current.reading.unit
        or prior.status != current.status
        or set(prior.provenance) != set(current.provenance)
    )


def _what_changed(prior: SemanticInterpretation, current: SemanticInterpretation) -> str:
    """Name the specific difference, when the model did not explain itself.

    A generic "new evidence changed the reading" reads badly beside a `revised_from` label that is
    often IDENTICAL to the new one — the common revision is not a reversal but a strengthening,
    where documentation arrives and a reading the data already supported stops being a guess. That
    is worth recording precisely, since the whole value of the revision is the change in how far the
    belief can be trusted."""
    changes = []
    if prior.reading.label != current.reading.label:
        changes.append(f"the reading changed from {prior.reading.label!r}")
    if prior.reading.scale != current.reading.scale:
        changes.append(f"the scale changed from {prior.reading.scale!r} to {current.reading.scale!r}")
    if prior.reading.unit != current.reading.unit:
        changes.append(f"the unit changed from {prior.reading.unit or 'none'!r} to {current.reading.unit or 'none'!r}")
    gained = set(current.provenance) - set(prior.provenance)
    if gained:
        changes.append(f"it is now {', '.join(sorted(p.value for p in gained))}")
    if prior.status != current.status:
        changes.append(f"confidence moved from {prior.status.value} to {current.status.value}")
    return "; ".join(changes) or "new evidence was considered"


def _empty(
    dataset: StructuredDataset, target: str, target_kind: str, bundle: EvidenceBundle,
    reason: str, *, findings: list[probes.ProbeResult] | None = None,
) -> SemanticInterpretation:
    """The honest failure. Keeps the observed shape — which is real and useful on its own — and
    records why no reading was reached, so a caller can still report the number truthfully."""
    return SemanticInterpretation(
        dataset_id=str(dataset.dataset_id),
        target=target,
        target_kind=target_kind,
        reading=Reading(label=""),
        supporting=tuple(
            EvidenceItem(kind=EVIDENCE_INVESTIGATION, statement=f.finding, source=f.tool)
            for f in (findings or [])
        ),
        contradicting=(EvidenceItem(kind="system", statement=reason),),
        status=Status.UNCERTAIN,
        provenance=(Provenance.OBSERVED,),
        investigations=tuple(f.line() for f in (findings or [])),
        observed=bundle.observed,
    )
