"""
Grounding firewall: ensures answers are derived from retrieved context.
Adapted from providers_rag/grounding.py RAGGroundingFirewall.
"""

import re
from typing import List, Set, Tuple

STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "from", "is", "are", "was", "were", "be", "been",
    "being", "have", "has", "had", "do", "does", "did", "will", "would",
    "could", "should", "may", "might", "can", "this", "that", "these",
    "those", "i", "you", "he", "she", "it", "we", "they", "what", "which",
    "who", "when", "where", "why", "how", "all", "each", "every", "both",
    "few", "more", "most", "other", "some", "such", "no", "not", "only",
    "same", "so", "than", "too", "very", "just", "also", "now", "if",
}


def _extract_terms(text: str) -> Set[str]:
    """Extract key terms from text, removing stopwords."""
    text = re.sub(r"[^\w\s]", " ", text.lower())
    return {t for t in text.split() if t not in STOPWORDS and len(t) > 2}


def check_grounding(
    answer: str,
    chunk_texts: List[str],
    min_grounding_score: float = 0.15,
    min_supporting_chunks: int = 1,
) -> Tuple[bool, float, str]:
    """
    Verify that the answer is grounded in the retrieved chunks.

    Returns (is_grounded, grounding_score, reason).
    """
    if not answer.strip() or not chunk_texts:
        return False, 0.0, "Empty answer or no chunks"

    answer_terms = _extract_terms(answer)
    if not answer_terms:
        return True, 1.0, "No key terms to verify"

    chunk_term_sets = [_extract_terms(c) for c in chunk_texts]

    # Compute overlap with each chunk
    overlaps = []
    supporting = 0
    for ct in chunk_term_sets:
        if not ct:
            overlaps.append(0.0)
            continue
        overlap = len(answer_terms & ct) / len(answer_terms)
        overlaps.append(overlap)
        if overlap > 0.05:
            supporting += 1

    best_score = max(overlaps) if overlaps else 0.0
    support_ratio = supporting / len(chunk_texts) if chunk_texts else 0.0
    grounding_score = best_score * 0.7 + support_ratio * 0.3

    if grounding_score < min_grounding_score or supporting < min_supporting_chunks:
        return (
            False,
            grounding_score,
            "Answer does not appear to be grounded in retrieved documents",
        )

    return True, grounding_score, ""
