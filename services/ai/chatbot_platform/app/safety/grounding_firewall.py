"""
Grounding firewall: ensures answers are derived from retrieved context.

Priority 5: NLI-based semantic entailment replaces primitive term-overlap.
Uses Natural Language Inference to verify if answer is semantically entailed by context.
"""

import asyncio
import logging
import re
from typing import List, Set, Tuple, Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

# Legacy term-overlap components (kept as fallback)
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

# ── NLI Model (Lazy-loaded with graceful fallback) ─────────────────────────
_nli_model = None
_nli_available = False


def _get_nli_model():
    """
    Lazy-load NLI model with graceful fallback.

    Loads if either ENABLE_NLI_GROUNDING (the real, currently-disabled
    decision path) or SHADOW_NLI_GROUNDING (measurement-only, see
    shadow_check_nli_grounding below) wants it — so shadow mode can run
    even while the real decision stays on term-overlap.
    """
    global _nli_model, _nli_available
    wants_model = settings.ENABLE_NLI_GROUNDING or getattr(settings, "SHADOW_NLI_GROUNDING", False)
    if _nli_model is None and wants_model and not _nli_available:
        try:
            from sentence_transformers import CrossEncoder
            _nli_model = CrossEncoder(settings.NLI_MODEL)
            _nli_available = True
            logger.info("NLI grounding model loaded: %s", settings.NLI_MODEL)
        except Exception as exc:
            logger.warning("NLI model failed to load (using term-overlap fallback): %s", exc)
            _nli_available = False
    return _nli_model if _nli_available else None


def _extract_terms(text: str) -> Set[str]:
    """Extract key terms from text, removing stopwords."""
    text = re.sub(r"[^\w\s]", " ", text.lower())
    return {t for t in text.split() if t not in STOPWORDS and len(t) > 2}


def _check_grounding_term_overlap(
    answer: str,
    chunk_texts: List[str],
    min_grounding_score: float = 0.15,
) -> Tuple[bool, float, str]:
    """Legacy term-overlap grounding (fallback method)."""
    answer_terms = _extract_terms(answer)
    if not answer_terms:
        return True, 1.0, "No key terms to verify"

    chunk_term_sets = [_extract_terms(c) for c in chunk_texts]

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

    if grounding_score < min_grounding_score:
        return (
            False,
            grounding_score,
            "Answer does not appear to be grounded in retrieved documents (term-overlap)",
        )

    return True, grounding_score, "Term-overlap grounding passed"


def _check_grounding_nli(
    answer: str,
    chunk_texts: List[str],
    entailment_threshold: float = 0.65,
) -> Tuple[bool, float, str]:
    """
    NLI-based grounding: Check if answer is semantically entailed by context.
    
    Uses cross-encoder NLI model to classify relationship as:
    - entailment (0): context implies answer
    - contradiction (1): context contradicts answer  
    - neutral (2): no relationship
    
    Returns (is_grounded, grounding_score, reason).
    """
    nli_model = _get_nli_model()
    if nli_model is None:
        raise RuntimeError("NLI model not available")

    if not answer.strip() or not chunk_texts:
        return False, 0.0, "Empty answer or no chunks"

    # Prepare premise-hypothesis pairs
    # We check: does context (premise) entail answer (hypothesis)?
    pairs = []
    for chunk in chunk_texts:
        # Create pairs for each chunk
        pairs.append([chunk, answer])

    try:
        # Get NLI predictions
        predictions = nli_model.predict(
            pairs, 
            batch_size=settings.NLI_BATCH_SIZE,
            show_progress_bar=False
        )
        
        # cross-encoder/nli-deberta-v3-base label order: 0=contradiction, 1=entailment, 2=neutral
        entailment_scores = []

        for pred in predictions:
            import numpy as np
            exp_pred = np.exp(pred - np.max(pred))
            probs = exp_pred / exp_pred.sum()
            entailment_prob = probs[1]  # index 1 = entailment for nli-deberta-v3-base
            entailment_scores.append(entailment_prob)
        
        # Best entailment score across all chunks
        best_entailment = max(entailment_scores) if entailment_scores else 0.0
        
        # Also check average to ensure multiple sources support it
        avg_entailment = sum(entailment_scores) / len(entailment_scores) if entailment_scores else 0.0
        
        # Combined score: weighted toward best but considers support
        grounding_score = best_entailment * 0.7 + avg_entailment * 0.3
        
        if best_entailment >= entailment_threshold:
            return (
                True,
                grounding_score,
                f"Answer is semantically entailed by context (entailment={best_entailment:.3f})"
            )
        elif best_entailment >= entailment_threshold * 0.5:
            # Weak grounding - still pass but flag for monitoring
            return (
                True,
                grounding_score,
                f"Weak grounding detected (entailment={best_entailment:.3f})"
            )
        else:
            return (
                False,
                grounding_score,
                f"Answer not grounded in context (entailment={best_entailment:.3f} < {entailment_threshold})"
            )
            
    except Exception as exc:
        logger.warning("NLI grounding check failed: %s", exc)
        raise RuntimeError(f"NLI check failed: {exc}")


# ── Shadow-mode: reformat-retry fix, measurement only ──────────────────────────
#
# Investigation (see /root/.claude/plans/splendid-conjuring-dream.md, "Milestone 4")
# found the real NLI failure mode is narrower than the .env comment describing it:
# not "bullet-point chunks" broadly, but specifically near-zero-grammar tabular
# shorthand (e.g. "Age 0-5: Amoxicillin 250mg BD x5/7"), which scores ~0 entailment
# even for a correct answer. Reformatting that exact kind of premise into a full
# sentence before scoring restored correct discrimination in empirical testing.
# Everything below computes that fix for comparison logging only — it never
# changes what check_grounding() actually returns or acts on.

_REFORMAT_PROMPT = """Rewrite the following text as ONE grammatically complete sentence.

Rules:
- Preserve every fact, number, unit, and term exactly as given.
- Do not add any information that isn't in the text.
- Do not remove any information that is in the text.
- Output only the rewritten sentence, nothing else.

Text: {chunk_text}

Rewritten sentence:"""


async def _reformat_premise_via_llm(chunk_text: str) -> Optional[str]:
    """
    Rewrite a terse/tabular chunk into a full sentence via the LLM, for a
    grounding-check retry. Returns None (never raises) if the call fails for
    any reason, so callers treat that as "retry unavailable."

    Uses this service's existing app.services.llm_client.call_llm() (already
    wired with real Groq/RunPod credentials) rather than shared.llm — see
    Milestone 4's Design section for why.
    """
    try:
        from app.services.llm_client import call_llm

        messages = [{"role": "user", "content": _REFORMAT_PROMPT.format(chunk_text=chunk_text)}]
        reformatted = await call_llm(messages, temperature=0.0, max_tokens=200)
        reformatted = (reformatted or "").strip()
        return reformatted or None
    except Exception as exc:
        logger.warning("Premise reformat for grounding retry failed: %s", exc)
        return None


def _entailment_scores(nli_model, pairs: List[List[str]]) -> List[float]:
    """Shared scoring helper: pairs -> entailment probabilities."""
    import numpy as np

    predictions = nli_model.predict(pairs, batch_size=settings.NLI_BATCH_SIZE, show_progress_bar=False)
    scores = []
    for pred in predictions:
        exp_pred = np.exp(pred - np.max(pred))
        probs = exp_pred / exp_pred.sum()
        scores.append(float(probs[1]))  # index 1 = entailment
    return scores


async def _check_grounding_nli_with_retry(
    answer: str,
    chunk_texts: List[str],
    entailment_threshold: float = 0.65,
) -> Tuple[bool, float, str]:
    """
    Async variant of _check_grounding_nli that retries once with an
    LLM-reformatted premise when the raw premise scores below threshold.

    The blocking CrossEncoder.predict() call runs via asyncio.to_thread so
    this never blocks the event loop (an improvement over the synchronous
    _check_grounding_nli, which is left untouched since it isn't on the live
    decision path today).
    """
    nli_model = _get_nli_model()
    if nli_model is None:
        raise RuntimeError("NLI model not available")

    if not answer.strip() or not chunk_texts:
        return False, 0.0, "Empty answer or no chunks"

    pairs = [[chunk, answer] for chunk in chunk_texts]
    scores = await asyncio.to_thread(_entailment_scores, nli_model, pairs)

    best_idx = max(range(len(scores)), key=lambda i: scores[i])
    best_entailment = scores[best_idx]
    avg_entailment = sum(scores) / len(scores)
    grounding_score = best_entailment * 0.7 + avg_entailment * 0.3

    if best_entailment >= entailment_threshold:
        return True, grounding_score, f"Answer is semantically entailed by context (entailment={best_entailment:.3f})"

    # Raw premise failed — retry once with a reformatted version of the
    # top-scoring chunk before giving up.
    reformatted = await _reformat_premise_via_llm(chunk_texts[best_idx])
    if reformatted is not None:
        retry_scores = await asyncio.to_thread(_entailment_scores, nli_model, [[reformatted, answer]])
        retry_entailment = retry_scores[0]
        if retry_entailment >= entailment_threshold:
            retry_grounding_score = retry_entailment  # single pair: best == avg
            return (
                True,
                retry_grounding_score,
                f"Answer is entailed after premise reformatting "
                f"(retry_entailment={retry_entailment:.3f}, raw_entailment={best_entailment:.3f})",
            )

    return (
        False,
        grounding_score,
        f"Answer not grounded in context (entailment={best_entailment:.3f} < {entailment_threshold}, "
        f"reformat retry did not help)",
    )


async def shadow_check_nli_grounding(
    answer: str,
    chunk_texts: List[str],
    actual_result: Tuple[bool, float, str],
    chatbot_id: str,
) -> None:
    """
    Compute NLI-with-reformat-retry grounding for comparison logging only.
    Never raises, never affects the actual grounding decision (`actual_result`
    is what check_grounding() really returned and rag_engine.py already acted
    on before this was ever called). See Milestone 4 in the plan doc.
    """
    actual_grounded, actual_score, actual_reason = actual_result
    try:
        shadow_grounded, shadow_score, shadow_reason = await _check_grounding_nli_with_retry(answer, chunk_texts)
    except Exception as exc:
        logger.warning("shadow_nli_grounding failed chatbot_id=%s error=%s", chatbot_id, exc)
        return

    logger.info(
        "shadow_nli_grounding",
        extra={
            "event": "shadow_nli_grounding",
            "chatbot_id": chatbot_id,
            "answer_preview": answer[:200],
            "actual_method": "nli" if settings.ENABLE_NLI_GROUNDING else "term_overlap",
            "actual_grounded": actual_grounded,
            "actual_score": round(actual_score, 4),
            "actual_reason": actual_reason,
            "shadow_method": "nli_with_reformat_retry",
            "shadow_grounded": shadow_grounded,
            "shadow_score": round(shadow_score, 4),
            "shadow_reason": shadow_reason,
            "used_reformat_retry": "reformatting" in shadow_reason,
            "agree": actual_grounded == shadow_grounded,
        },
    )


def extract_citations(text: str) -> List[str]:
    """Extract bracket-style citation IDs from a response (e.g. [doc1], [2])."""
    return re.findall(r"\[([^\]]+)\]", text)


def check_grounding(
    answer: str,
    chunk_texts: List[str],
    min_grounding_score: float = 0.35,  # raised from 0.15 — 15% overlap was decorative
    min_supporting_chunks: int = 1,
) -> Tuple[bool, float, str]:
    """
    Verify that the answer is grounded in the retrieved chunks.
    
    Priority 5: Uses NLI-based semantic entailment when available.
    Falls back to legacy term-overlap if NLI model unavailable.
    
    Returns (is_grounded, grounding_score, reason).
    """
    # Try NLI-based grounding first (if enabled and available)
    if settings.ENABLE_NLI_GROUNDING:
        try:
            is_grounded, score, reason = _check_grounding_nli(
                answer, 
                chunk_texts,
                entailment_threshold=settings.NLI_ENTAILMENT_THRESHOLD
            )
            logger.debug(
                "NLI grounding check: grounded=%s, score=%.3f, reason=%s",
                is_grounded, score, reason
            )
            return is_grounded, score, reason
        except RuntimeError:
            # NLI not available, fall through to term-overlap
            pass
        except Exception as exc:
            logger.warning("NLI grounding failed, using fallback: %s", exc)
    
    # Fallback: Legacy term-overlap grounding
    logger.debug("Using term-overlap fallback for grounding check")
    return _check_grounding_term_overlap(answer, chunk_texts, min_grounding_score)
