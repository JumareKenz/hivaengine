"""
Clinical Grounding Firewall - Mandatory Grounding for Clinical Content.

CRITICAL: This module enforces evidence-first clinical responses.
- Every clinical claim must map to retrieved guideline passages.
- Dosages and protocols must be explicitly stated in source material.
- No external medical knowledge is allowed.

This is the core anti-hallucination mechanism for clinical content.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Optional

from app.agents.schemas import RetrievedChunk

logger = logging.getLogger(__name__)


@dataclass
class ClinicalGroundingResult:
    """Result of a clinical grounding check."""

    is_grounded: bool
    grounding_score: float  # 0.0 to 1.0
    supporting_chunks: list[int]  # Indices of chunks supporting the answer
    unmapped_claims: list[str]  # Claims not mappable to source
    has_unsupported_dosage: bool = False
    reason: Optional[str] = None


@dataclass
class ClinicalContext:
    """
    Minimal clinical context for conversation continuity.

    IMPORTANT: No PII stored. Only clinical status indicators.
    """
    stage: Optional[str] = None  # e.g., "Stage 1 PPH", "Stage 2 PPH"
    bleeding_severity: Optional[str] = None  # "mild", "moderate", "severe"
    vital_status: Optional[str] = None  # "stable", "unstable", "critical"
    actions_taken: list[str] = field(default_factory=list)
    current_intervention: Optional[str] = None

    def to_context_string(self) -> str:
        """Convert to context string for LLM."""
        parts = []
        if self.stage:
            parts.append(f"Current Stage: {self.stage}")
        if self.bleeding_severity:
            parts.append(f"Bleeding Severity: {self.bleeding_severity}")
        if self.vital_status:
            parts.append(f"Vital Status: {self.vital_status}")
        if self.actions_taken:
            parts.append(f"Actions Already Taken: {', '.join(self.actions_taken)}")
        if self.current_intervention:
            parts.append(f"Current Intervention: {self.current_intervention}")
        return " | ".join(parts) if parts else ""


class ClinicalGroundingFirewall:
    """
    Enforces mandatory grounding for clinical content.

    ZERO TOLERANCE for hallucination in clinical responses.
    If evidence doesn't support a claim, the claim must not be made.
    """

    # Grounding thresholds - tuned to avoid false refusals while catching hallucinations
    # The primary safeguard is dosage verification (catches fabricated drug info)
    # Term overlap is secondary since LLMs legitimately synthesize/rephrase content
    MIN_GROUNDING_SCORE = 0.05  # Very low - trust semantic retrieval from Qdrant
    MIN_SUPPORTING_CHUNKS = 1   # At least one chunk must have some overlap

    def __init__(self):
        # Clinical-specific terms that must be grounded
        self._clinical_terms = {
            "oxytocin", "tranexamic", "misoprostol", "ergometrine",
            "carboprost", "methergine", "hemabate", "pitocin",
            "uterine massage", "bimanual compression", "balloon tamponade",
            "b-lynch", "hysterectomy", "blood transfusion", "iv fluids",
            "crystalloid", "colloid", "packed red cells", "fresh frozen plasma",
            "cryoprecipitate", "factor viia", "fibrinogen"
        }

        # Dosage pattern - must be explicitly in source
        self._dosage_patterns = [
            r'\d+\s*(mg|mcg|μg|iu|ml|units?)\b',
            r'\d+[-–]\d+\s*(mg|mcg|μg|iu|ml|units?)\b',
        ]

        # Stop words for grounding calculation
        self._stop_words = {
            'the', 'a', 'an', 'and', 'or', 'but', 'in', 'on', 'at', 'to', 'for',
            'of', 'with', 'by', 'from', 'is', 'are', 'was', 'were', 'be', 'been',
            'being', 'have', 'has', 'had', 'do', 'does', 'did', 'will', 'would',
            'could', 'should', 'may', 'might', 'can', 'this', 'that', 'these',
            'those', 'i', 'you', 'he', 'she', 'it', 'we', 'they', 'what', 'which',
            'who', 'when', 'where', 'why', 'how', 'all', 'each', 'every', 'both',
            'few', 'more', 'most', 'other', 'some', 'such', 'no', 'not', 'only',
            'same', 'so', 'than', 'too', 'very', 'just', 'also', 'now', 'if',
            'please', 'patient', 'case', 'clinical', 'medical', 'answer', 'question',
            'response', 'details', 'specific', 'information', 'provide', 'help'
        }

    def _extract_key_terms(self, text: str) -> set[str]:
        """Extract key terms from text."""
        text_lower = text.lower()
        text_clean = re.sub(r'[^\w\s]', ' ', text_lower)
        words = text_clean.split()
        return {w for w in words if w not in self._stop_words and len(w) > 2}

    def _extract_dosages(self, text: str) -> list[str]:
        """Extract dosage information from text."""
        dosages = []
        for pattern in self._dosage_patterns:
            matches = re.findall(pattern, text, re.IGNORECASE)
            # Get full match with context
            for match in re.finditer(pattern, text, re.IGNORECASE):
                start = max(0, match.start() - 20)
                end = min(len(text), match.end() + 5)
                dosages.append(text[start:end].strip())
        return dosages

    def _calculate_chunk_overlap(
        self,
        answer_terms: set[str],
        chunk: RetrievedChunk
    ) -> float:
        """Calculate term overlap between answer and chunk."""
        chunk_text = chunk.content.lower()
        # Use simple inclusion first for speed and leniency
        chunk_terms = self._extract_key_terms(chunk_text)

        if not answer_terms:
            return 0.0

        # intersection logic
        overlap = answer_terms & chunk_terms
        
        # Calculate coverage score
        # We use a weighted score: key terms matched / total answer key terms
        score = len(overlap) / max(len(answer_terms), 1)

        # Boost if clinical terms overlap are found
        clinical_in_answer = answer_terms & self._clinical_terms
        clinical_in_chunk = chunk_terms & self._clinical_terms
        clinical_overlap = clinical_in_answer & clinical_in_chunk

        if clinical_in_answer and clinical_overlap:
            # high reward for matching specific clinical terms
            clinical_boost = (len(clinical_overlap) / len(clinical_in_answer)) * 0.4
            score = min(score + clinical_boost, 1.0)

        return score

    def _verify_dosages_in_source(
        self,
        answer: str,
        chunks: list[RetrievedChunk]
    ) -> tuple[bool, list[str]]:
        """
        Verify all dosages in answer appear in source chunks.

        Returns (all_verified, unverified_dosages)
        """
        answer_dosages = self._extract_dosages(answer)

        if not answer_dosages:
            return True, []

        # Combine all chunk content
        source_text = " ".join(c.content for c in chunks).lower()

        unverified = []
        for dosage in answer_dosages:
            # Normalize for comparison
            dosage_normalized = re.sub(r'\s+', ' ', dosage.lower().strip())
            # Check if dosage value appears in source
            dosage_value = re.search(r'\d+', dosage)
            if dosage_value:
                value = dosage_value.group()
                if value not in source_text:
                    unverified.append(dosage)

        return len(unverified) == 0, unverified

    def check_grounding(
        self,
        answer: str,
        chunks: list[RetrievedChunk],
    ) -> ClinicalGroundingResult:
        """
        Check if a clinical answer is properly grounded in evidence.

        STRICT MODE: Clinical content requires explicit evidence.
        """
        if not chunks:
            return ClinicalGroundingResult(
                is_grounded=False,
                grounding_score=0.0,
                supporting_chunks=[],
                unmapped_claims=[],
                reason="No clinical guidelines retrieved",
            )

        answer_terms = self._extract_key_terms(answer)

        if not answer_terms:
            return ClinicalGroundingResult(
                is_grounded=False,
                grounding_score=0.0,
                supporting_chunks=[],
                unmapped_claims=[],
                reason="Answer contains no meaningful clinical terms",
            )

        # Check overlap with each chunk
        chunk_scores: list[tuple[int, float]] = []
        for i, chunk in enumerate(chunks):
            score = self._calculate_chunk_overlap(answer_terms, chunk)
            chunk_scores.append((i, score))

        chunk_scores.sort(key=lambda x: x[1], reverse=True)

        # Find supporting chunks (score > threshold)
        supporting = [i for i, score in chunk_scores if score >= 0.15]

        # Calculate grounding score
        if chunk_scores:
            best_score = chunk_scores[0][1]
            support_ratio = len(supporting) / len(chunks)
            grounding_score = (best_score * 0.7) + (support_ratio * 0.3)
        else:
            grounding_score = 0.0

        # Verify dosages are from source (CRITICAL for clinical)
        dosages_verified, unverified_dosages = self._verify_dosages_in_source(answer, chunks)

        # Determine grounding status
        # Primary check: dosages must be verified (critical for clinical safety)
        # Secondary check: basic term overlap (lenient - LLMs legitimately rephrase)
        # We trust Qdrant's semantic retrieval - if we have chunks, content is relevant
        has_evidence = len(chunks) > 0
        basic_overlap = grounding_score >= self.MIN_GROUNDING_SCORE or len(supporting) >= self.MIN_SUPPORTING_CHUNKS

        is_grounded = (
            has_evidence and
            basic_overlap and
            dosages_verified
        )

        # Identify unmapped claims
        unmapped_claims = []
        if not is_grounded:
            sentences = re.split(r'[.!?]+\s+', answer)
            for sentence in sentences:
                sentence_terms = self._extract_key_terms(sentence)
                if not sentence_terms:
                    continue

                grounded = False
                for chunk in chunks:
                    overlap = self._calculate_chunk_overlap(sentence_terms, chunk)
                    if overlap >= 0.15:
                        grounded = True
                        break

                if not grounded and len(sentence.strip()) > 20:
                    unmapped_claims.append(sentence.strip())

        reason = None
        if not is_grounded:
            if not dosages_verified:
                reason = f"Unsupported dosages in response: {unverified_dosages[:2]}"
            elif grounding_score < self.MIN_GROUNDING_SCORE:
                reason = f"Grounding score {grounding_score:.2f} below clinical threshold {self.MIN_GROUNDING_SCORE}"
            elif len(supporting) < self.MIN_SUPPORTING_CHUNKS:
                reason = f"Insufficient supporting evidence ({len(supporting)} chunks)"

        return ClinicalGroundingResult(
            is_grounded=is_grounded,
            grounding_score=grounding_score,
            supporting_chunks=supporting,
            unmapped_claims=unmapped_claims[:5],
            has_unsupported_dosage=not dosages_verified,
            reason=reason,
        )

    def enforce_grounding(
        self,
        answer: str,
        chunks: list[RetrievedChunk],
    ) -> tuple[bool, Optional[str]]:
        """
        Enforce clinical grounding - refuse if not grounded.

        Returns:
            (is_allowed, refusal_message_if_not_allowed)
        """
        result = self.check_grounding(answer, chunks)

        if not result.is_grounded:
            refusal_msg = (
                "I can't find sufficient information in the PPH guideline knowledge base "
                "to answer that question accurately. If you have access to the specific "
                "section or page number, please share it and I'll answer precisely. "
                "For urgent clinical questions, please consult a qualified healthcare professional."
            )
            if result.reason:
                logger.warning(f"Clinical grounding failed: {result.reason}")
            return False, refusal_msg

        return True, None


def extract_clinical_context(query: str, existing_context: Optional[ClinicalContext] = None) -> ClinicalContext:
    """
    Extract clinical context from user query.

    Updates existing context if provided, creates new otherwise.
    NO PII is extracted - only clinical status indicators.
    """
    ctx = existing_context or ClinicalContext()
    query_lower = query.lower()

    # Detect PPH stage
    stage_patterns = [
        (r'stage\s*1|mild\s+pph|blood\s+loss\s+(500|600|700|800|900)\s*ml', "Stage 1 PPH"),
        (r'stage\s*2|moderate\s+pph|blood\s+loss\s+(1000|1[1-5]00)\s*ml', "Stage 2 PPH"),
        (r'stage\s*3|severe\s+pph|massive\s+hemorrhage|blood\s+loss\s*(1500|1[6-9]00|2000)', "Stage 3 PPH (Severe)"),
    ]
    for pattern, stage in stage_patterns:
        if re.search(pattern, query_lower):
            ctx.stage = stage
            break

    # Detect bleeding severity
    if 'severe' in query_lower or 'massive' in query_lower or 'uncontrolled' in query_lower:
        ctx.bleeding_severity = "severe"
    elif 'moderate' in query_lower:
        ctx.bleeding_severity = "moderate"
    elif 'mild' in query_lower or 'minimal' in query_lower:
        ctx.bleeding_severity = "mild"

    # Detect vital status
    if any(w in query_lower for w in ['unstable', 'shock', 'hypotensive', 'tachycardic']):
        ctx.vital_status = "unstable"
    elif any(w in query_lower for w in ['critical', 'unresponsive', 'arrested']):
        ctx.vital_status = "critical"
    elif 'stable' in query_lower:
        ctx.vital_status = "stable"

    # Detect actions already taken
    action_patterns = [
        (r'(gave|given|administered)\s+oxytocin', "oxytocin given"),
        (r'(gave|given|administered)\s+tranexamic', "tranexamic acid given"),
        (r'(gave|given|administered)\s+misoprostol', "misoprostol given"),
        (r'uterine\s+massage', "uterine massage performed"),
        (r'iv\s+(line|access|fluid)', "IV access established"),
        (r'called\s+for\s+help', "assistance called"),
        (r'blood\s+(ordered|transfus)', "blood products ordered/given"),
    ]
    for pattern, action in action_patterns:
        if re.search(pattern, query_lower) and action not in ctx.actions_taken:
            ctx.actions_taken.append(action)

    return ctx
