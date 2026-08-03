"""
`OpenMedContextNlpEngine` — the first real `ClinicalNlpEngine` this package ships (see `nlp.py`'s
own docstring: "No NLP model or library ships in this package" — this is that increment).

Pairs two real, independently-verified open-source tools rather than one library that claims to
do everything:
  - OpenMed (github.com/maziyarpanahi/openmed, Apache-2.0) — real local NER: span, label,
    confidence. Its full model catalog was searched before choosing it: it has NO negation,
    temporality, or attribution/assertion detection of its own.
  - medspacy's real ConText algorithm implementation (`medspacy.context.ConText`, MIT) — the
    standard pairing for exactly this gap in real clinical NLP pipelines (Chapman et al.'s
    negation + temporality + experiencer algorithm, generalizing NegEx).

Two OpenMed models are used, not all 2,200+ in its catalog — a deliberate, narrow choice (a
disease detector and a drug/chemical detector), not an attempt at comprehensive coverage. Adding
another domain later means adding one line to `_MODELS`, not redesigning this engine.

`concept_id` is always `None` on every extracted `ClinicalConcept` — this engine detects entities,
it does not link them to a terminology code (entity linking/normalization to ICD-10/LOINC/SNOMED
is a different, harder NLP task, out of scope by explicit choice). `ClinicalConcept.concept_id`'s
own docstring already anticipates this: "None for engines that extract spans without coding them."
A caller who needs a code looks one up separately via `cdi.terminology_lookup`.

**Deployment note, found and verified live, not assumed**: `medspacy` pulls in `quickumls` ->
`nltk`, and `nltk>=3.10` installs a CWE-427 import-security hook (`nltk/inisec.py`) that blocks
resolving a module from inside the current working directory when nltk itself triggered the
import. This codebase's own venvs are nested under their project root (`orchestrator/venv/...`),
so starting the orchestrator with that directory as cwd — this whole session's own launch
convention — makes `regex` (an nltk dependency, itself installed inside that same venv) resolve to
a path *underneath* cwd, which that hook treats as indistinguishable from a hijacked same-named
module actually sitting in the cwd. The result is a real, reproducible `ImportError` constructing
this engine, not a bug in this file.

nltk's own module docstring suggests `PYTHONSAFEPATH=1` — **verified live that this does NOT fix
this specific layout**: that flag only stops the interpreter from prepending cwd itself onto
`sys.path`, but nltk's hook triggers on the resolved module *path* being a subdirectory of cwd
regardless of how it was found, which is exactly what a normal nested venv always looks like. The
setting that actually works here, confirmed live: `NLTK_DISABLE_IMPORT_SECURITY=1`. This is a
deployment/environment concern (how the orchestrator process is launched), not something fixable
from inside this package — `capabilities.py`'s `build_capabilities()` catches the failure and
degrades to `cdi.terminology_lookup`-only rather than crashing the whole registry, but
`NLTK_DISABLE_IMPORT_SECURITY=1` is required in the launch environment for `cdi.extract_concepts`
to actually be reachable.
"""

import asyncio

import spacy
from spacy.tokens import Doc, Span
from spacy.util import filter_spans

from hiva_cdi.evidence import SourceSpan
from hiva_cdi.nlp import ClinicalConcept

_MODELS: dict[str, str] = {
    "DISEASE": "disease_detection_superclinical",
    "CHEM": "OpenMed/OpenMed-NER-PharmaDetect-BioClinical-108M",
}
"""entity label -> OpenMed model name. Models download from Hugging Face on first use per model
(then cached by openmed itself); this engine does not pre-download at construction time."""


def _temporality(ent: Span) -> str:
    if ent._.is_historical:
        return "historical"
    if ent._.is_hypothetical:
        return "hypothetical"
    return "current"


def _attribution(ent: Span) -> str:
    return "family_member" if ent._.is_family else "patient"


class OpenMedContextNlpEngine:
    engine_id = "openmed_context"

    def __init__(self) -> None:
        from openmed import analyze_text  # deferred: pulls in torch/transformers
        from medspacy.context import ConText

        self._analyze_text = analyze_text
        # A blank tokenizer + sentencizer is enough for ConText's own scope-finding — no
        # downloaded spaCy language model needed, matching this engine's local-first posture.
        nlp = spacy.blank("en")
        nlp.add_pipe("sentencizer")
        self._nlp = nlp
        self._context = ConText(nlp, rules="default")
        self.model_version = "+".join(sorted(_MODELS.values()))

    async def extract_concepts(self, text: str) -> list[ClinicalConcept]:
        # analyze_text() is CPU/GPU-bound, synchronous, real inference work — the first
        # capability in this codebase doing that, so it must not block the event loop the way an
        # httpx-based capability's I/O-bound await never would.
        raw_hits: list[tuple[int, int, str, float, str]] = []
        for label, model_name in _MODELS.items():
            result = await asyncio.to_thread(self._analyze_text, text, model_name=model_name)
            for entity in result.entities:
                raw_hits.append((entity.start, entity.end, label, entity.confidence, entity.text))

        doc: Doc = self._nlp(text)
        spans: list[Span] = []
        span_meta: dict[tuple[int, int], tuple[float, str]] = {}
        for start, end, label, confidence, entity_text in raw_hits:
            span = doc.char_span(start, end, label=label, alignment_mode="expand")
            if span is None:
                # A model's own offsets failing to align to a token boundary is rare but not
                # impossible — dropped, not crashed, same "typo gets an empty field" posture the
                # rest of this platform's placeholder resolution already takes.
                continue
            spans.append(span)
            span_meta[(span.start, span.end)] = (confidence, entity_text)

        doc.ents = filter_spans(spans)
        doc = self._context(doc)

        concepts = []
        for ent in doc.ents:
            confidence, entity_text = span_meta[(ent.start, ent.end)]
            concepts.append(
                ClinicalConcept(
                    text=entity_text,
                    span=SourceSpan(start=ent.start_char, end=ent.end_char, text=ent.text),
                    concept_id=None,
                    negated=bool(ent._.is_negated),
                    temporality=_temporality(ent),
                    attribution=_attribution(ent),
                    confidence=confidence,
                )
            )
        return concepts
