"""
Security filter: PII and credential detection in responses.
Adapted from providers_rag/security.py SecurityFilter.
"""

import re
from typing import Tuple

CREDENTIAL_PATTERNS = [
    re.compile(r"password\s*[=:]\s*\S+", re.IGNORECASE),
    re.compile(r"api[_-]?key\s*[=:]\s*\S+", re.IGNORECASE),
    re.compile(r"\bgsk_[A-Za-z0-9]{20,}\b"),  # Groq
    re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),    # OpenAI
    re.compile(r"secret\s*[=:]\s*\S+", re.IGNORECASE),
    re.compile(r"bearer\s+[A-Za-z0-9\-_.]{20,}", re.IGNORECASE),
    re.compile(r"private[_-]?key\s*[=:]\s*\S+", re.IGNORECASE),
]

ADMIN_PATTERNS = [
    re.compile(r"admin\s+password", re.IGNORECASE),
    re.compile(r"root\s+password", re.IGNORECASE),
    re.compile(r"\bbackdoor\b", re.IGNORECASE),
    re.compile(r"\bbypass\s+security\b", re.IGNORECASE),
]

PII_PATTERNS = [
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),   # SSN
    re.compile(r"\b\d{16}\b"),                # Credit card (basic)
]


def check_response_security(text: str) -> Tuple[bool, str]:
    """
    Check response for leaked credentials, PII, or dangerous content.
    Returns (is_safe, reason).
    """
    for pat in CREDENTIAL_PATTERNS:
        if pat.search(text):
            return False, "Response contains potential credential leak"

    for pat in ADMIN_PATTERNS:
        if pat.search(text):
            return False, "Response contains admin/security bypass content"

    for pat in PII_PATTERNS:
        if pat.search(text):
            return False, "Response contains potential PII"

    # Email detection (PII)
    if re.search(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b", text):
        return False, "Response contains email address"

    return True, ""


def contains_sensitive_info(text: str) -> Tuple[bool, str]:
    """Alias for check_response_security (backwards compatibility)."""
    is_safe, reason = check_response_security(text)
    if not is_safe:
        return True, reason
    return False, ""
