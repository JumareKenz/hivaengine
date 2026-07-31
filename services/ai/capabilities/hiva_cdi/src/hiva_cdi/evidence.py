"""
The shape every CDI finding must carry, per Phase 2's own requirement: "Every recommendation
must include: source evidence, confidence, rule triggered, terminology version, model version,
audit history."

This is the one piece of Phase 2B that is genuinely content — not a protocol — because it is not
clinical content. It is a discipline: a finding that cannot state where it came from, how
confident it is, and which terminology/rule/model version produced it is not a finding this
platform will emit. Every protocol in this package (`rules.py`, `nlp.py`) returns findings shaped
like this; nothing downstream has to guess whether provenance was included.

Audit history is deliberately NOT a field here — it already exists, for free, as the fabric's own
hash-chained audit log (every capability invocation is audited by the host). An `Evidence` object
carries the fields *specific to a clinical claim*; the invocation-level audit trail is the
platform's, not this package's, to duplicate.
"""

from pydantic import BaseModel, Field


class SourceSpan(BaseModel):
    """Where in the source text a finding's evidence lives — a document offset, not a clinical
    claim. `text` is the exact substring, kept alongside the offsets so a caller doesn't have to
    re-slice the original document to see what was matched."""

    document_id: str | None = None
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    text: str


class Evidence(BaseModel):
    source_spans: list[SourceSpan] = Field(
        default_factory=list,
        description="Where this finding's supporting evidence was found. Empty only for "
        "findings that are not text-grounded (e.g. a rule evaluated over structured fields).",
    )
    confidence: float = Field(ge=0.0, le=1.0)
    rule_id: str | None = Field(
        default=None, description="Identifier of the rule that triggered, if any (rule-based "
        "findings only — a pure NLP extraction may have no rule_id)."
    )
    terminology_version: dict[str, str] = Field(
        default_factory=dict,
        description="Code-system versions this finding's terminology binding assumed, e.g. "
        "{'icd10cm': '2026'}. Empty for findings that touch no coded terminology.",
    )
    model_version: str | None = Field(
        default=None, description="Identifier of the NLP/ML model that produced this finding, "
        "if one was involved. None for pure rule evaluations."
    )

    def is_complete(self) -> bool:
        """A finding is only as trustworthy as its provenance. This does not raise — callers
        decide what to do with an incomplete Evidence (reject it, flag it for review) — it just
        answers the question honestly rather than each caller re-deriving the check."""
        has_provenance = bool(self.rule_id) or bool(self.model_version)
        has_grounding = bool(self.source_spans) or bool(self.terminology_version)
        return has_provenance and has_grounding
