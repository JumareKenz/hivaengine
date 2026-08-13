"""
Deterministic check that an LLM's prose about a data sample only names identifiers that were
actually IN that sample.

Exists because of a live failure that nothing else in the stack could catch (2026-08-10, analyst
field test). Asked to name the most interesting statistical outlier, the sample-and-narrate path
produced a confident table naming clinician `phi_tok_oPOi2kchOVNoRBbMm6vsgA`, with a specialty, a
metric and a value — and that token exists nowhere in the dataset's 3,440 real identifiers. It was
not a mis-read row; it was an invented provider. Reproduced identically on two separate runs, so
not a sampling fluke either.

Every other guard in this codebase watches numbers. This one watches *identity*, which is the more
dangerous thing to get wrong: a wrong number is an error, while a confidently named entity that
does not exist sends an analyst looking for a person who was never in the data — and, if it
happened to collide with a real token, would attribute one clinician's behaviour to another.

The check is exact rather than probabilistic: pseudonymous tokens carry a known prefix and are
opaque strings, so "did this token appear in the rows the model was shown?" is a set membership
test with no false positives. Nothing here interprets, scores, or asks a model to self-assess —
the same posture as the sample caveat and the false-memory correction it sits alongside.
"""

from __future__ import annotations

import json
import logging
import re

from app.core.phi_token_service import _TOKEN_PREFIX

logger = logging.getLogger("hiva.core.grounded_narration")

_TOKEN_RE = re.compile(rf"{re.escape(_TOKEN_PREFIX)}[A-Za-z0-9_\-]+")

REDACTION = "[unverified identifier removed]"

_FABRICATION_NOTE = (
    "\n\n⚠️ **{count} identifier{plural} in the answer above did not appear in the sampled rows "
    "and {verb} been removed.** They were not real entities in this dataset. Treat any claim that "
    "rested on {pronoun} as unsupported — the surrounding figures may be equally ungrounded."
)


def qualify_long_format_rows(
    rows: list[dict], metric_name_column: str | None, metric_value_column: str | None
) -> list[dict]:
    """Rename each row's generic value key to the metric that row actually measures.

    In a long-format dataset `Value` is not one quantity — it is every quantity, sharing a column.
    Handed a flat sample, a model reads that column as commensurable and does the one thing that
    is never valid: it pools across metrics. Live (2026-08-10, analyst field test), four
    consecutive questions produced tables "ranking" metrics by average `Value`, placing
    "Time in In Basket per Day" (minutes) above "Turnaround Time - CC Charts" (hours) and
    "New Patient Level of Service - Level 3" (a proportion) as though the numbers meant the same
    thing, and calling the winner "the most promising target for efficiency work".

    Prevention by construction rather than instruction: after this transform there is no `Value`
    column to average, so the invalid operation cannot be expressed. The prompt already carried a
    warning against exactly this and it did not hold — consistent with everything else this
    session has established about instructions the model may decline.
    """
    if not metric_name_column or not metric_value_column:
        return rows

    qualified: list[dict] = []
    for row in rows:
        metric = row.get(metric_name_column)
        if not isinstance(metric, str) or metric_value_column not in row:
            qualified.append(row)
            continue
        new_row = {k: v for k, v in row.items() if k != metric_value_column}
        new_row[f"{metric} (value)"] = row[metric_value_column]
        qualified.append(new_row)
    return qualified


def fit_rows_to_budget(rows: list[dict], budget: int) -> tuple[list[dict], str]:
    """As many WHOLE rows as fit in `budget` characters of JSON, plus that JSON.

    Replaces `json.dumps(rows)[:8000]`, which cut the payload mid-object: the model received
    malformed JSON ending in a half-written row, and — worse — the answer above it carried a
    deterministic caveat announcing 200 rows when barely fifteen had survived. A disclosure that
    overstates what the model actually saw is not a caveat, it is a second error.
    """
    if not rows:
        return [], "[]"

    kept: list[dict] = []
    for row in rows:
        candidate = kept + [row]
        text = json.dumps(candidate)
        if len(text) > budget and kept:
            break
        kept = candidate
    return kept, json.dumps(kept)


def tokens_in(text: str) -> set[str]:
    """Every pseudonymous identifier mentioned in a piece of text."""
    return set(_TOKEN_RE.findall(text))


def verify_narrated_identifiers(answer: str, sample_rows: list[dict]) -> str:
    """Redact identifiers the model named that were never in the rows it was given.

    Redacting rather than merely warning: an invented identifier left in place is still there to
    be copied into a ticket, a spreadsheet, or a conversation with the clinician it does not
    describe. The note that replaces it is deliberately blunt about what that implies for the rest
    of the answer, because a model willing to invent an entity is not a reliable narrator of the
    numbers attached to it.
    """
    if not answer:
        return answer

    named = tokens_in(answer)
    if not named:
        return answer

    grounded: set[str] = set()
    for row in sample_rows:
        for value in row.values():
            if isinstance(value, str) and value.startswith(_TOKEN_PREFIX):
                grounded.add(value)

    invented = named - grounded
    if not invented:
        return answer

    logger.warning(
        "Narrated answer named %d identifier(s) absent from its own sample: %s",
        len(invented), sorted(invented),
    )
    for token in invented:
        answer = answer.replace(token, REDACTION)

    count = len(invented)
    return answer + _FABRICATION_NOTE.format(
        count=count,
        plural="" if count == 1 else "s",
        verb="has" if count == 1 else "have",
        pronoun="it" if count == 1 else "them",
    )


# ---------------------------------------------------------------------------
# Numeric grounding — the same discipline `verify_narrated_identifiers` applies
# to identity, applied to quantity
# ---------------------------------------------------------------------------

_NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")
"""The lookbehind matters: without it, "closed in 1-2 days" yields a spurious -2, and a
verifier that reports phantom problems gets ignored."""
_LABEL_WINDOW = 90
"""How far either side of a number to look for the metric it is being attributed to. Wide enough
to span "averages 14.5 appointments closed in 1-2 days", narrow enough not to reach the previous
sentence's subject."""


def _canonical(number: str) -> str:
    cleaned = number.replace(",", "").rstrip(".")
    try:
        value = float(cleaned)
    except ValueError:
        return cleaned
    return f"{value:.6g}"


def numbers_in(text: str) -> set[str]:
    return {_canonical(m.group()) for m in _NUMBER.finditer(text or "")}


def _rounds_to(candidate: str, source: str) -> bool:
    """True when `candidate` is `source` shown to fewer decimals — 14.5 for 14.51, 1224 for
    1223.6. Rewriting a number to fewer digits is normal prose, and flagging it would bury the
    real defect in noise."""
    try:
        c, s = float(candidate), float(source)
    except ValueError:
        return False
    if c == s:
        return True
    for places in range(0, 4):
        if round(s, places) == c:
            return True
    return abs(s) > 0 and abs(c - s) / abs(s) < 0.005


def verify_narrated_numbers(answer: str, sources: list[str]) -> tuple[str, list[str]]:
    """Check every number in a generated narrative against the findings it was written from.

    Two failures are possible and only the second is interesting. A number that appears NOWHERE in
    the source was invented — rare, and the existing prompt mostly prevents it. A number that
    exists in the source but has been attached to the WRONG metric is the one that actually
    happened: asked for the headline story, the summariser wrote "those entities average 14.5
    appointments closed in 1-2 days" when 14.51 was that cohort's *secure chat messages per
    appointment* and "appointments closed in 1-2 days" was the definition of the cohort, not a
    value. Every digit was real. The sentence was false.

    So the check is on PAIRS, not values: a number may sit beside a metric name only if the source
    puts them together. Returns the answer with a disclosure appended, and the list of problems —
    it never silently edits, for the same reason `verify_narrated_identifiers` doesn't."""
    if not answer or not sources:
        return answer, []

    source_numbers = set()
    pairs: set[tuple[str, str]] = set()
    labels: set[str] = set()
    for source in sources:
        found = [_canonical(m.group()) for m in _NUMBER.finditer(source)]
        source_numbers.update(found)
        for label in _metric_labels(source):
            labels.add(label)
            for number in found:
                pairs.add((number, label))

    problems = []
    for match in _NUMBER.finditer(answer):
        value = _canonical(match.group())
        grounded = any(_rounds_to(value, s) for s in source_numbers)
        if not grounded:
            problems.append(f"{match.group()} does not appear in the findings it was written from")
            continue
        window = answer[max(0, match.start() - _LABEL_WINDOW): match.end() + _LABEL_WINDOW].lower()
        nearby = [label for label in labels if _label_present(label, window)]
        if not nearby:
            continue
        for label in nearby:
            if any(_rounds_to(value, s) for s, l in pairs if l == label):
                break
        else:
            problems.append(
                f"{match.group()} is attributed to \"{nearby[0]}\", which is not the metric that "
                "number belongs to"
            )

    if not problems:
        return answer, []

    listed = "\n".join(f"  - {p}" for p in dict.fromkeys(problems))
    return (
        answer
        + "\n\n⚠️ **Some figures above could not be matched to the findings they came from.**\n"
        + listed
        + "\n\nThe findings themselves are computed and correct; it is this summary's wording that "
        "is unreliable. Read the finding list rather than the prose for any number that matters.",
        problems,
    )


_LABEL_CANDIDATE = re.compile(r"\*\*(.+?)\*\*|`([^`]+)`|^([A-Z][\w '/()\-]{4,60}?)\s+—", re.MULTILINE)


_STOPWORDS = frozenset({"the", "and", "per", "of", "in", "to", "by", "for", "a", "an", "on", "with"})


def _label_tokens(text: str) -> set[str]:
    return {
        t for t in re.split(r"[^a-z0-9]+", text.lower())
        if len(t) > 2 and t not in _STOPWORDS and not t.isdigit()
    }


MIN_LABEL_TOKENS = 2
"""A "label" of one common word cannot identify a metric. Found while building this: the bolded
"**1224% higher**" in a finding was read as a metric name, its only token was "higher", that
matched almost any window, and the number sitting beside it was then accepted as correctly
attributed — the check passed by matching nothing in particular."""


def _label_present(label: str, window: str) -> bool:
    """Whether a window of prose is talking about this metric.

    Token containment rather than substring: a summariser writes "appointments closed in 1-2 days"
    for a metric stored as "Appointments Closed - 1 to 2 Days", and a literal match sees nothing.
    ALL distinctive tokens must be present, which keeps a partial word overlap from claiming a
    metric is being discussed when it isn't."""
    tokens = _label_tokens(label)
    if len(tokens) < MIN_LABEL_TOKENS:
        return False
    return tokens <= _label_tokens(window)


def _metric_labels(source: str) -> set[str]:
    """Metric names as a code-authored finding writes them — bolded, backticked, or leading a line
    before an em dash. Deliberately conservative: a label this misses simply isn't checked, while
    a label this invents would reject correct prose."""
    labels = set()
    for match in _LABEL_CANDIDATE.finditer(source or ""):
        label = next((g for g in match.groups() if g), "").strip().lower()
        # A bolded QUANTITY is not a metric name. Findings bold their effect sizes
        # ("**1224% higher**"), and reading those as labels made the pair check meaningless.
        if len(label) < 5 or len(_label_tokens(label)) < MIN_LABEL_TOKENS:
            continue
        if not re.search(r"[a-z]{3}", label) or re.match(r"^[\d.,%\s]+", label):
            continue
        labels.add(label)
    return labels
