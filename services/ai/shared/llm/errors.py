"""
Shared LLM error hierarchy.

Adopted from main_rag's app/services/llm_client.py, which already had the
most complete hierarchy of the three pre-existing clients. Every provider
call in shared/llm/providers.py raises one of these so callers only need to
catch this hierarchy, regardless of which provider actually served the call.
"""

from __future__ import annotations


class LLMError(Exception):
    """Base exception for LLM provider errors."""


class LLMRateLimitError(LLMError):
    """Raised when a provider rate-limits the request (HTTP 429)."""


class LLMTimeoutError(LLMError):
    """Raised when a provider request times out."""


__all__ = ["LLMError", "LLMRateLimitError", "LLMTimeoutError"]
