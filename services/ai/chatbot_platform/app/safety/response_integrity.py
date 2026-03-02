"""
Response integrity validator: truncation, formatting, and quality checks.
Adapted from providers_rag/integrity.py ResponseIntegrityValidator.
"""

import re
from typing import Tuple


def validate_response_integrity(text: str) -> Tuple[bool, str]:
    """
    Validate that a response is well-formed and complete.
    Returns (is_valid, reason).
    """
    if not text or len(text.strip()) < 20:
        return False, "Response too short"

    if len(text) > 5000:
        return False, "Response exceeds maximum length"

    # Check for truncation (no sentence-ending punctuation)
    stripped = text.rstrip()
    if stripped and not re.search(r"[.!?:)\]]\s*$", stripped):
        # Allow list items ending without punctuation
        if not re.search(r"[-•]\s*\S+\s*$", stripped):
            return False, "Response appears truncated"

    # Check for merged words (lowercase immediately followed by uppercase, >15 chars)
    merged = re.findall(r"[a-z][A-Z]", text)
    if len(merged) > 3:
        return False, "Response contains merged words"

    return True, ""


def clean_response(text: str) -> str:
    """Normalize and clean a response."""
    import unicodedata
    # Normalize unicode
    text = unicodedata.normalize("NFKC", text)
    # Replace non-breaking spaces
    text = text.replace("\u00a0", " ")
    # Remove zero-width characters
    text = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", text)
    # Collapse multiple spaces
    text = re.sub(r" {2,}", " ", text)
    # Collapse excessive newlines
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
