"""
RAG engine: hybrid retrieval + grounded generation with 5-layer safety.

Pipeline:
  Query → Classify → Hybrid Retrieve (pgvector + tsvector via RRF)
        → Confidence gate → Grounded LLM generation → Safety gates → Response
"""

import logging
import re
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.chatbot import Chatbot
from app.models.document import DocumentChunk
from app.safety.grounding_firewall import check_grounding
from app.safety.query_classifier import classify_query
from app.safety.response_integrity import clean_response, validate_response_integrity
from app.safety.security_filter import check_response_security
from app.services.embedding_service import embed_query
from app.services.llm_client import call_llm

logger = logging.getLogger(__name__)

GROUNDED_SYSTEM_PROMPT = """You are a helpful assistant that answers questions ONLY using the provided context.

STRICT RULES:
1. ANSWER ONLY FROM CONTEXT: Your answer must come ENTIRELY from the retrieved context below.
2. NEVER HALLUCINATE: Do not make up information or use external knowledge.
3. VERBATIM WHEN PRECISE: For procedures and policies, closely paraphrase the source.
4. NO CITATIONS IN RESPONSE: Citations are tracked separately.
5. ADMIT UNCERTAINTY: If the context is incomplete, say what IS available.
6. BE PROFESSIONAL: Use clear language, bullet points for steps, concise but complete.
"""


@dataclass
class RetrievedChunk:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    content: str
    score: float
    section_heading: Optional[str] = None
    page_number: Optional[int] = None
    chunk_index: int = 0


@dataclass
class RAGResult:
    answer: str
    confidence_level: str  # HIGH, MEDIUM, LOW, NONE
    confidence_score: float
    is_grounded: bool
    citations: List[Dict]
    retrieval_time_ms: int = 0
    generation_time_ms: int = 0
    is_refusal: bool = False


async def hybrid_retrieve(
    db: AsyncSession,
    chatbot_id: uuid.UUID,
    query: str,
    top_k: int = 7,
    dense_weight: float = 0.7,
    sparse_weight: float = 0.3,
) -> List[RetrievedChunk]:
    """
    Hybrid retrieval: pgvector cosine similarity + tsvector BM25-like ranking.
    Results fused via Reciprocal Rank Fusion (RRF).
    """
    query_embedding = embed_query(query).tolist()

    # Dense retrieval (pgvector cosine distance)
    dense_sql = text("""
        SELECT id, document_id, content, section_heading, page_number, chunk_index,
               1 - (embedding <=> (:query_vec)::vector) AS score
        FROM document_chunks
        WHERE chatbot_id = :chatbot_id
        ORDER BY embedding <=> (:query_vec)::vector
        LIMIT :limit
    """)
    dense_result = await db.execute(dense_sql, {
        "query_vec": str(query_embedding),
        "chatbot_id": str(chatbot_id),
        "limit": top_k * 2,
    })
    dense_rows = dense_result.fetchall()

    # Sparse retrieval (tsvector)
    sparse_sql = text("""
        SELECT id, document_id, content, section_heading, page_number, chunk_index,
               ts_rank_cd(search_vector, plainto_tsquery('english', :query)) AS score
        FROM document_chunks
        WHERE chatbot_id = :chatbot_id
          AND search_vector @@ plainto_tsquery('english', :query)
        ORDER BY score DESC
        LIMIT :limit
    """)
    sparse_result = await db.execute(sparse_sql, {
        "query": query,
        "chatbot_id": str(chatbot_id),
        "limit": top_k * 2,
    })
    sparse_rows = sparse_result.fetchall()

    # RRF fusion - track both RRF rank score and original similarity scores
    rrf_scores: Dict[str, float] = defaultdict(float)
    chunk_map: Dict[str, RetrievedChunk] = {}
    similarity_scores: Dict[str, float] = {}  # Track raw similarity scores for confidence
    k = 60  # RRF constant

    for rank, row in enumerate(dense_rows):
        cid = str(row.id)
        rrf_scores[cid] += dense_weight / (k + rank + 1)
        if cid not in chunk_map:
            chunk_map[cid] = RetrievedChunk(
                chunk_id=row.id, document_id=row.document_id,
                content=row.content, score=row.score,
                section_heading=row.section_heading,
                page_number=row.page_number, chunk_index=row.chunk_index,
            )
            similarity_scores[cid] = row.score  # Store dense similarity score

    for rank, row in enumerate(sparse_rows):
        cid = str(row.id)
        rrf_scores[cid] += sparse_weight / (k + rank + 1)
        if cid not in chunk_map:
            chunk_map[cid] = RetrievedChunk(
                chunk_id=row.id, document_id=row.document_id,
                content=row.content, score=row.score,
                section_heading=row.section_heading,
                page_number=row.page_number, chunk_index=row.chunk_index,
            )
            similarity_scores[cid] = row.score  # Store sparse score

    # Sort by fused RRF score and take top_k
    sorted_ids = sorted(rrf_scores, key=rrf_scores.get, reverse=True)[:top_k]
    results = []
    for cid in sorted_ids:
        chunk = chunk_map[cid]
        # Use the best similarity score from either dense or sparse for confidence
        chunk.score = similarity_scores.get(cid, 0.0)
        results.append(chunk)

    return results


def compute_confidence(top_score: float, chatbot: Chatbot) -> Tuple[str, float]:
    """Compute confidence level from top retrieval score."""
    if top_score >= 0.75:
        return "HIGH", top_score
    elif top_score >= 0.6:
        return "MEDIUM", top_score
    elif top_score >= chatbot.min_confidence:
        return "LOW", top_score
    return "NONE", top_score


async def query_chatbot(
    db: AsyncSession,
    chatbot: Chatbot,
    user_query: str,
) -> RAGResult:
    """
    Full RAG pipeline for a chatbot query.

    1. Query classification
    2. Hybrid retrieval (pgvector + tsvector)
    3. Confidence gating
    4. Grounded generation
    5. Safety gates (security, integrity, grounding)
    """
    # --- Layer 1: Query Classification ---
    domain_kws = (chatbot.domain_keywords or {}).get("keywords", [])
    classification = classify_query(user_query, domain_kws)

    if classification["is_greeting"]:
        answer = chatbot.welcome_message or "Hello! How can I help you today?"
        return RAGResult(
            answer=answer,
            confidence_level="HIGH", confidence_score=1.0,
            is_grounded=True, citations=[],
        )

    if classification["is_thanks"]:
        return RAGResult(
            answer="You're welcome! Feel free to ask if you have more questions.",
            confidence_level="HIGH", confidence_score=1.0,
            is_grounded=True, citations=[],
        )

    if classification["is_offtopic"] and chatbot.strict_domain:
        answer = chatbot.fallback_message or "I can only answer questions related to our domain. Please ask something relevant."
        return RAGResult(
            answer=answer,
            confidence_level="NONE", confidence_score=0.0,
            is_grounded=True, citations=[], is_refusal=True,
        )

    # --- Layer 2: Hybrid Retrieval ---
    retrieval_start = time.time()
    chunks = await hybrid_retrieve(db, chatbot.id, user_query, top_k=chatbot.top_k)
    retrieval_time_ms = int((time.time() - retrieval_start) * 1000)

    if not chunks:
        answer = chatbot.fallback_message or "I apologize, but I don't have enough relevant information to answer that question."
        return RAGResult(
            answer=answer,
            confidence_level="NONE", confidence_score=0.0,
            is_grounded=True, citations=[],
            retrieval_time_ms=retrieval_time_ms, is_refusal=True,
        )

    # --- Layer 3: Confidence Gating ---
    top_score = max(c.score for c in chunks)
    confidence_level, confidence_score = compute_confidence(top_score, chatbot)

    if confidence_level == "NONE":
        answer = chatbot.fallback_message or "I apologize, but I don't have enough information to answer that question accurately. Please try rephrasing or ask something else."
        return RAGResult(
            answer=answer,
            confidence_level="NONE", confidence_score=confidence_score,
            is_grounded=True, citations=[],
            retrieval_time_ms=retrieval_time_ms, is_refusal=True,
        )

    # --- Layer 4: Grounded Generation ---
    # Build context from top chunks (limit to max_context_docs)
    context_chunks = chunks[:settings.DEFAULT_MAX_CONTEXT_DOCS]
    context_parts = []
    for i, c in enumerate(context_chunks, 1):
        heading = f" ({c.section_heading})" if c.section_heading else ""
        context_parts.append(f"[Document {i}{heading}]\n{c.content}")
    context = "\n\n---\n\n".join(context_parts)

    # Build persona prompt
    persona = chatbot.system_prompt or ""
    system_prompt = GROUNDED_SYSTEM_PROMPT
    if persona:
        system_prompt = f"{persona}\n\n{GROUNDED_SYSTEM_PROMPT}"

    user_prompt = f"""RETRIEVED CONTEXT:
{context}

USER QUESTION: {user_query}

Based ONLY on the context above, provide a helpful answer. If the context doesn't contain the needed information, say so clearly."""

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    generation_start = time.time()
    max_retries = 2
    answer = ""
    is_grounded = True
    grounding_score = 1.0

    for attempt in range(max_retries + 1):
        try:
            raw_answer = await call_llm(
                messages,
                temperature=chatbot.temperature,
                max_tokens=settings.DEFAULT_MAX_RESPONSE_TOKENS,
            )
            answer = clean_response(raw_answer)

            # --- Layer 5a: Security Filter ---
            is_safe, reason = check_response_security(answer)
            if not is_safe:
                logger.warning("Security filter triggered: %s", reason)
                return RAGResult(
                    answer=chatbot.fallback_message,
                    confidence_level="NONE", confidence_score=0.0,
                    is_grounded=False, citations=[],
                    retrieval_time_ms=retrieval_time_ms,
                    generation_time_ms=int((time.time() - generation_start) * 1000),
                    is_refusal=True,
                )

            # --- Layer 5b: Integrity Check ---
            is_valid, reason = validate_response_integrity(answer)
            if not is_valid and attempt < max_retries:
                logger.info("Integrity check failed (attempt %d): %s", attempt + 1, reason)
                continue

            # --- Layer 5c: Grounding Firewall ---
            if chatbot.enable_grounding:
                chunk_texts = [c.content for c in context_chunks]
                is_grounded, grounding_score, reason = check_grounding(answer, chunk_texts)
                if not is_grounded and attempt < max_retries:
                    logger.info("Grounding check failed (attempt %d): %s", attempt + 1, reason)
                    continue
            else:
                is_grounded = True
                grounding_score = 1.0

            break  # All checks passed

        except Exception as e:
            logger.error("LLM call failed (attempt %d): %s", attempt + 1, e)
            if attempt == max_retries:
                # Fallback: use best chunk content directly
                answer = context_chunks[0].content if context_chunks else (chatbot.fallback_message or "I apologize, but I couldn't generate a response. Please try again.")

    # Detect pure "not in context" LLM responses and replace with configured fallback.
    # Only fires when the response is essentially a pure refusal with no substantive content
    # (i.e., no bullet points, no numbered lists, no long explanatory sentences).
    NOT_IN_CONTEXT_PATTERNS = re.compile(
        r"(provided (context|documents?)|retrieved context|the (context|documents?)).{0,80}"
        r"(do(es)?n['\u2019]?t (contain|have|include|address|cover)|not contain|no information|cannot answer)",
        re.IGNORECASE,
    )
    if not answer or not answer.strip():
        answer = chatbot.fallback_message or "I don't have information about that. Please contact support."
    elif NOT_IN_CONTEXT_PATTERNS.search(answer):
        # Only replace if there's no substantive content beyond the refusal phrase
        # (no bullets/numbered items/paragraphs with actual info)
        has_structure = bool(re.search(r"(\n[-*•]\s|\n\d+[.)]\s|\*\*)", answer))
        is_short_refusal = len(answer.strip()) < 350
        if is_short_refusal and not has_structure:
            answer = chatbot.fallback_message or "I don't have information about that. Please contact support."

    generation_time_ms = int((time.time() - generation_start) * 1000)

    # Build citations
    citations = []
    if chatbot.enable_citations:
        for c in context_chunks:
            citations.append({
                "document_id": str(c.document_id),
                "chunk_index": c.chunk_index,
                "content_preview": c.content[:150],
                "score": round(c.score, 4),
                "section_heading": c.section_heading,
            })

    return RAGResult(
        answer=answer,
        confidence_level=confidence_level,
        confidence_score=round(confidence_score, 4),
        is_grounded=is_grounded if chatbot.enable_grounding else True,
        citations=citations,
        retrieval_time_ms=retrieval_time_ms,
        generation_time_ms=generation_time_ms,
    )
