"""
Pure PHI transform functions (ADR-011) — no I/O, no database, no crypto. Everything here is a
plain function of its input, which is exactly what makes it unit-testable without a Postgres
connection and safe to call from `PhiRedactingConnector` on every query result without adding
latency beyond what pseudonymization's token-vault lookup already costs.

Reversible pseudonymization (the `direct_identifier` strategy) is deliberately NOT here — it needs
the token vault (a database) and tenant key material, so it lives in `phi_token_service.py`. This
module only holds the three irreversible generalizers and the free-text regex backstop.
"""

from __future__ import annotations

import re
from datetime import date, datetime

# ── Generalization ───────────────────────────────────────────────────────────

_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_MAX_AGE_BEFORE_AGGREGATION = 89
"""Mirrors HIPAA Safe Harbor's own rule: ages over 89 must be aggregated into a single bucket
rather than reported precisely, since very old age combined with other quasi-identifiers narrows
re-identification risk sharply. Not a Nigerian-specific rule — a deliberately borrowed, well-
established threshold rather than an invented one."""


def generalize_dob(value: str | date | datetime | None) -> str | None:
    """Exact date of birth -> birth year only. Accepts an ISO-ish date string, a `date`/`datetime`,
    or None (passthrough — a missing value carries no information to generalize)."""
    if value is None:
        return None
    if isinstance(value, (date, datetime)):
        return str(value.year)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return stripped
        match = _ISO_DATE_RE.match(stripped)
        if match:
            return match.group(1)
        # Not ISO-shaped — return a fixed, honest placeholder rather than guessing a parse that
        # could silently leak the original format (e.g. a locale-specific "03/03/1990").
        return "[REDACTED_DATE]"
    return "[REDACTED_DATE]"


def generalize_age(value: int | str | None) -> str | None:
    """Ages over 89 collapse to "90+"; everything else passes through as a string. An age alone is
    weakly identifying — the risk is in combination with other quasi-identifiers, which this
    function cannot see, so it only applies the one universally-agreed aggregation threshold."""
    if value is None:
        return None
    try:
        age = int(value)
    except (TypeError, ValueError):
        return "[REDACTED_AGE]"
    if age > _MAX_AGE_BEFORE_AGGREGATION:
        return "90+"
    return str(age)


def generalize_geography(value: str | None) -> str | None:
    """Reduces a comma-separated geographic value to its coarsest (last) component — e.g.
    "12 Ahmadu Bello Way, Wuse II, Abuja Municipal, FCT" -> "FCT". A single-component value (a
    column already holding just an LGA or state name, as the `quasi_identifier` taxonomy expects —
    a full street address is classified `direct_identifier` and pseudonymized, never generalized)
    passes through unchanged, since it is already coarse. This is a text heuristic, not geocoding —
    it does not know Nigerian administrative geography, it only knows "the last comma-separated
    part is coarser than the first." Documented as a known limitation, not silently assumed exact.
    """
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return stripped
    if "," in stripped:
        return stripped.rsplit(",", 1)[-1].strip()
    return stripped


# ── Free-text regex backstop ─────────────────────────────────────────────────
# Extends chatbot_platform/app/services/validation_service.py's PII_PATTERNS (email, Nigerian
# phone, 11-digit NIN/BVN) — reimplemented locally rather than imported, since the orchestrator and
# chatbot_platform are separate deployable services with independent dependency trees; this is the
# same "same idea, own copy" relationship credential_crypto.py already has between chatbot_platform
# and admin_chat.

_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_NG_PHONE_RE = re.compile(r"\b(?:\+?234|0)[7-9][0-1]\d{8}\b")
_NIN_BVN_RE = re.compile(r"\b\d{11}\b")
_DOB_SHAPED_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")

_FREE_TEXT_PATTERNS: dict[str, re.Pattern[str]] = {
    "EMAIL": _EMAIL_RE,
    "PHONE": _NG_PHONE_RE,
    "NIN_OR_BVN": _NIN_BVN_RE,
    "DATE": _DOB_SHAPED_RE,
}


def redact_free_text(text: str | None) -> str:
    """Regex backstop for free-text columns and narrative scrubbing (ADR-011's Layer 2). Matches
    are replaced with a labeled placeholder, never silently dropped, so a redaction is visible
    rather than looking like missing data. Does NOT catch a name embedded in prose with no
    structural pattern to match — that gap is stated explicitly in ADR-011, not hidden here.
    """
    if not text:
        return text or ""
    result = text
    for label, pattern in _FREE_TEXT_PATTERNS.items():
        result = pattern.sub(f"[REDACTED_{label}]", result)
    return result
