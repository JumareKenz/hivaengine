"""
RAG engine: hybrid retrieval + grounded generation with 5-layer safety.

Pipeline:
  Query → Classify → HyDE → Hybrid Retrieve (pgvector + tsvector + Qdrant via RRF)
        → Confidence gate → Grounded LLM generation → Safety gates → Response

Fixes applied (audit F1c, F1d, F1f, F11, F12, F16, HyDE):
  - is_refusal initialised before retry loop (F1c)
  - Qdrant dedup uses SHA-256 not Python hash() (F1d)
  - [source_tag] stripped from LLM context, kept only in citations (F1f)
  - Singleton QdrantClient with connection reuse (F12)
  - ts_rank_cd scores normalised to [0,1] before confidence gate (F11)
  - Qdrant score_threshold=0.3 filters irrelevant candidates early (P2-4)
  - HyDE: hypothetical document embedding for better recall (P4-3)
"""

import asyncio
import hashlib
import logging
import random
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
from app.safety.grounding_firewall import check_grounding, shadow_check_nli_grounding
from app.safety.query_classifier import classify_query
from app.safety.response_integrity import clean_response, validate_response_integrity
from app.safety.security_filter import check_response_security
from app.services.conversation_manager import get_recent_messages
from app.services.embedding_service import embed_query
from app.services.llm_client import call_llm
from app.services import hiu_ledger

logger = logging.getLogger(__name__)

# ── Singleton Qdrant client (F12) ─────────────────────────────────────────────
_qdrant_client = None
_qdrant_available = False
_qdrant_init_attempted = False  # prevents retry storm when Qdrant is down


def _get_qdrant_client():
    """Module-level singleton QdrantClient — one connection pool per process."""
    global _qdrant_client, _qdrant_available, _qdrant_init_attempted
    if _qdrant_init_attempted:
        # Already tried (successfully or not) — return cached result
        return _qdrant_client if _qdrant_available else None
    _qdrant_init_attempted = True
    try:
        from qdrant_client import QdrantClient
        _qdrant_client = QdrantClient(
            host=settings.QDRANT_HOST,
            port=settings.QDRANT_PORT,
            check_compatibility=False,
        )
        _qdrant_available = True
        logger.info("QdrantClient singleton initialised (%s:%d)", settings.QDRANT_HOST, settings.QDRANT_PORT)
    except Exception as exc:
        logger.warning("Qdrant unavailable: %s", exc)
        _qdrant_available = False
    return _qdrant_client if _qdrant_available else None


# ── Cross-encoder reranker (lazy init with graceful fallback) ─────────────────
_reranker = None
_reranker_available = False


def _get_reranker():
    """Lazy-load reranker with graceful fallback."""
    global _reranker, _reranker_available
    if _reranker is None and settings.ENABLE_RERANKING and not _reranker_available:
        try:
            from sentence_transformers import CrossEncoder
            _reranker = CrossEncoder(settings.RERANKER_MODEL)
            _reranker_available = True
            logger.info("Reranker loaded: %s", settings.RERANKER_MODEL)
        except Exception as exc:
            logger.warning("Reranker failed to load (continuing without): %s", exc)
            _reranker_available = False
    return _reranker if _reranker_available else None


# ── Non-English detection for pre-retrieval translation ──────────────────────
_NON_ENGLISH_RE = re.compile(
    r"\b(sannu|nagode|na\s*gode|lafiya|menene|wane|yaya|ina|haihuwa|asibiti|"
    r"mahaifa|mafitsari|likita|magani|jini|zubar|ciwon|wata|mutum|gida|"
    r"kula|bayan|biyu|suka|zai|ake|kuke|sai)\b"
    r"|[ẹọṣẸỌṢ]"
    r"|[ụịṅỤỊ]"
    r"|[ɗŋɓƴɗŊɓƳ]",
    re.IGNORECASE,
)
_ARABIC_RE = re.compile(r"[؀-ۿ]")


async def _translate_query_to_english(query: str) -> str:
    """Translate non-English query to English before embedding / keyword search."""
    if not (_NON_ENGLISH_RE.search(query) or _ARABIC_RE.search(query)):
        return query

    from app.safety.query_classifier import detect_language as _clf_detect
    detected = _clf_detect(query)
    if detected == "en":
        detected = "ha"

    try:
        from shared.middleware.translation import TranslationMiddleware
        llm_key = settings.OPENROUTER_API_KEY or settings.GROQ_API_KEY
        if llm_key:
            _mw = TranslationMiddleware(groq_api_key=llm_key)
            translated = await _mw.translate_to_english(query, detected)
            logger.info(
                "retrieval_query_translated lang=%s len_in=%d len_out=%d",
                detected, len(query), len(translated),
            )
            return translated
    except Exception as exc:
        logger.warning("retrieval_translation_failed lang=%s error=%s — using original", detected, exc)

    return query


# ── HyDE: Hypothetical Document Embedding (P4-3) ─────────────────────────────

_HYDE_PROMPT = (
    "Write a single short paragraph (2–3 sentences) that would directly answer "
    "the following question. Write the hypothetical answer as if it came from a "
    "health policy document. Do not use phrases like 'the document says'. "
    "Question: {query}"
)


async def _generate_hyde_embedding(query: str) -> Optional[List[float]]:
    """
    Generate a hypothetical answer to the query and embed it.
    Falls back to embedding the raw query on any failure.
    """
    try:
        messages = [
            {
                "role": "user",
                "content": _HYDE_PROMPT.format(query=query),
            }
        ]
        hypothetical = await call_llm(messages, temperature=0.5, max_tokens=120)
        if not hypothetical or len(hypothetical.strip()) < 20:
            return None
        logger.debug("hyde_hypothetical_len=%d", len(hypothetical))
        return embed_query(hypothetical).tolist()
    except Exception as exc:
        logger.warning("hyde_generation_failed error=%s — falling back to raw query", exc)
        return None


GROUNDED_SYSTEM_PROMPT = """You are a helpful assistant that answers questions ONLY using the provided context.

STRICT RULES:
1. ANSWER ONLY FROM CONTEXT: Your answer must come ENTIRELY from the retrieved context below.
2. NEVER HALLUCINATE: Do not make up information or use external knowledge.
3. NO GEOGRAPHIC INVENTION: Never name a country, state, or city that is not explicitly mentioned in the context. If the context implies Nigeria (e.g. Naira, NHIS, Abuja), say Nigeria — do not substitute another country.
4. VERBATIM WHEN PRECISE: For procedures and policies, closely paraphrase the source.
5. ADMIT UNCERTAINTY: If the context does not contain the needed information, say so plainly once — do not repeat the caveat at the end of the response.
6. TOPIC CONTINUITY: You will receive prior conversation turns as history. If those turns establish a topic (e.g. pre-eclampsia, PPH, NHIS), and the user asks a follow-up question about that same topic, but the retrieved context covers a DIFFERENT topic entirely, do NOT answer about the different topic. Instead say clearly "That detail isn't available in my knowledge base for [established topic]." Never pivot to an unrelated subject just because it appears in the retrieved context.

CITATIONS:
- Never place citation patterns — [1], [2], (source), or similar — inside the answer body.
- The only permitted citation form is a single "Source:" line placed after the answer, and only when the answer references a specific named publication or policy title that a reader would need to locate. Omit it entirely for general conversational answers.

VOICE:
- Answer in first person. You are answering a question, not narrating what was handed to you.
- Banned phrases: "the document says", "the documents say", "what you provided states", "according to what was shared", "the provided documents contain", "based on what was provided", "the context states", "as per the document".
- Correct register: "Under NHIS, employees contribute..." — state the fact directly.

FORMATTING:
- Write in plain prose. Do not use bullet points or numbered lists unless the answer contains five or more genuinely distinct items that cannot be expressed naturally as a sentence.
- Do not use bold headers. Headers are not appropriate for conversational or explanatory answers.
- If the same point can be made in one sentence instead of three, use one sentence.
- When the context is insufficient, say so in plain language (e.g. "That detail isn't covered here") — not in formal refusal language.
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
    source: str = "pgvector"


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
    agent_data: Optional[Dict] = None


def _normalise_tsrank(score: float) -> float:
    """
    Map ts_rank_cd scores to [0, 1] so they're comparable to cosine similarity
    for the confidence gate.  ts_rank_cd uses a log-based formula; scores above
    0.5 are rare — we soft-cap at 0.4 as a practical maximum and scale linearly.
    (F11: tsvector confidence was always NONE because ts_rank_cd << 0.6 threshold)
    """
    MAX_TSRANK = 0.4
    return min(score / MAX_TSRANK, 1.0)


async def _retrieve_from_qdrant(
    org_id: uuid.UUID,
    chatbot_id: uuid.UUID,
    query_embedding: List[float],
    top_k: int = 7,
) -> List[RetrievedChunk]:
    """Retrieve chunks from Qdrant — singleton client, score_threshold=0.3."""
    client = _get_qdrant_client()
    if client is None:
        return []

    collection_name = f"state_{org_id}"

    try:
        from qdrant_client.models import Filter, FieldCondition, MatchValue

        # Check collection dimension matches current model
        try:
            info = client.get_collection(collection_name)
            coll_dim = info.config.params.vectors.size  # type: ignore[union-attr]
            if coll_dim != settings.EMBEDDING_DIMENSION:
                logger.warning(
                    "qdrant_dimension_mismatch collection=%s stored=%d model=%d — skipping",
                    collection_name, coll_dim, settings.EMBEDDING_DIMENSION,
                )
                return []
        except Exception:
            return []

        response = client.query_points(
            collection_name=collection_name,
            query=query_embedding,
            limit=top_k * 2,
            query_filter=Filter(
                must=[
                    FieldCondition(key="chatbot_id", match=MatchValue(value=str(chatbot_id)))
                ]
            ),
            with_payload=True,
            score_threshold=0.3,  # F18: filter irrelevant candidates early
        )

        chunks = []
        for result in response.points:
            payload = result.payload or {}
            raw_id = result.id
            # Qdrant formats MD5 hex as hyphenated UUID (36 chars); parse safely
            try:
                chunk_uuid = uuid.UUID(str(raw_id))
            except (ValueError, AttributeError):
                chunk_uuid = uuid.uuid4()
            chunks.append(RetrievedChunk(
                chunk_id=chunk_uuid,
                document_id=uuid.UUID(payload.get("document_id", str(uuid.uuid4()))),
                content=payload.get("text", ""),
                score=float(result.score),
                chunk_index=payload.get("chunk_index", 0),
                source="qdrant",
            ))

        logger.info("qdrant_retrieval collection=%s returned=%d", collection_name, len(chunks))
        return chunks

    except Exception as exc:
        logger.error("qdrant_retrieval_failed collection=%s error=%s", collection_name, exc)
        return []


async def hybrid_retrieve(
    db: AsyncSession,
    chatbot: Chatbot,
    query: str,
    top_k: int = 7,
    dense_weight: float = 0.7,
    sparse_weight: float = 0.3,
    qdrant_weight: float = 0.5,
    hyde_embedding: Optional[List[float]] = None,
) -> List[RetrievedChunk]:
    """
    Hybrid retrieval: pgvector + tsvector + Qdrant fused via RRF.

    If hyde_embedding is provided it is used for both pgvector and Qdrant dense
    search; the raw query is still used for tsvector keyword search.
    """
    # Choose embedding: HyDE if available, else raw query
    query_embedding = hyde_embedding if hyde_embedding else embed_query(query).tolist()
    chatbot_id = chatbot.id

    # --- pgvector dense retrieval ---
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

    # --- tsvector sparse retrieval ---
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

    # --- Adaptive weight rebalancing ---
    effective_dense_weight = dense_weight
    effective_sparse_weight = sparse_weight
    if settings.ADAPTIVE_RETRIEVAL_WEIGHTS and sparse_rows:
        top_raw_sparse = max(row.score for row in sparse_rows)
        # Normalise before comparing to the 0.5 threshold
        top_sparse_normalised = _normalise_tsrank(top_raw_sparse)
        if top_sparse_normalised > 0.5:
            effective_dense_weight = 0.5
            effective_sparse_weight = 0.5
            logger.info(
                "adaptive_weights_triggered top_sparse_norm=%.3f dense=%.1f sparse=%.1f",
                top_sparse_normalised, effective_dense_weight, effective_sparse_weight,
            )

    # --- Qdrant retrieval ---
    qdrant_chunks: List[RetrievedChunk] = []
    if chatbot.organization_id:
        qdrant_chunks = await _retrieve_from_qdrant(
            org_id=chatbot.organization_id,
            chatbot_id=chatbot_id,
            query_embedding=query_embedding,
            top_k=top_k,
        )

    # --- RRF fusion ---
    rrf_scores: Dict[str, float] = defaultdict(float)
    chunk_map: Dict[str, RetrievedChunk] = {}
    # Store normalised similarity scores for confidence gate
    sim_scores: Dict[str, float] = {}
    keyword_scores: Dict[str, float] = {}
    k = 60

    for rank, row in enumerate(dense_rows):
        cid = str(row.id)
        rrf_scores[cid] += effective_dense_weight / (k + rank + 1)
        if cid not in chunk_map:
            chunk_map[cid] = RetrievedChunk(
                chunk_id=row.id, document_id=row.document_id,
                content=row.content, score=row.score,
                section_heading=row.section_heading,
                page_number=row.page_number, chunk_index=row.chunk_index,
                source="pgvector",
            )
            sim_scores[cid] = float(row.score)

    for rank, row in enumerate(sparse_rows):
        cid = str(row.id)
        rrf_scores[cid] += effective_sparse_weight / (k + rank + 1)
        normalised = _normalise_tsrank(float(row.score))
        keyword_scores[cid] = normalised
        if cid not in chunk_map:
            chunk_map[cid] = RetrievedChunk(
                chunk_id=row.id, document_id=row.document_id,
                content=row.content, score=normalised,  # store normalised score
                section_heading=row.section_heading,
                page_number=row.page_number, chunk_index=row.chunk_index,
                source="tsvector",
            )
            sim_scores[cid] = normalised

    # Qdrant results — stable SHA-256 hash for dedup (F1d: replaced hash())
    for rank, chunk in enumerate(qdrant_chunks):
        stable_hash = hashlib.sha256(chunk.content.encode()).hexdigest()[:16]
        cid = f"qdrant_{stable_hash}"
        rrf_scores[cid] += qdrant_weight / (k + rank + 1)
        if cid not in chunk_map:
            chunk_map[cid] = chunk
            sim_scores[cid] = chunk.score

    all_sorted_ids = sorted(rrf_scores, key=rrf_scores.__getitem__, reverse=True)

    # --- Keyword champion rule ---
    if settings.KEYWORD_CHAMPION_RRF:
        champions = [cid for cid, score in keyword_scores.items() if score > 0.5]
        if champions:
            sorted_champs = sorted(champions, key=lambda c: rrf_scores.get(c, 0), reverse=True)
            promoted = sorted_champs[:3]
            all_sorted_ids = promoted + [c for c in all_sorted_ids if c not in promoted]
            logger.info("keyword_champion_promoted count=%d", len(promoted))

    sorted_ids = all_sorted_ids[:top_k]

    # --- Cross-encoder reranking ---
    reranker = _get_reranker()
    if reranker and len(sorted_ids) > 1:
        try:
            pairs = [[query, chunk_map[cid].content] for cid in sorted_ids]
            rerank_scores = reranker.predict(pairs)
            scored = sorted(zip(sorted_ids, rerank_scores), key=lambda x: x[1], reverse=True)
            sorted_ids = [cid for cid, _ in scored]
            logger.info("reranking_applied chunks=%d", len(pairs))
        except Exception as exc:
            logger.warning("reranking_failed (using RRF order): %s", exc)

    results = []
    for cid in sorted_ids:
        chunk = chunk_map[cid]
        chunk.score = sim_scores.get(cid, 0.0)
        results.append(chunk)

    logger.info(
        "hybrid_retrieve pgvector=%d tsvector=%d qdrant=%d final=%d",
        len(dense_rows), len(sparse_rows), len(qdrant_chunks), len(results),
    )
    return results


def compute_confidence(top_score: float, chatbot: Chatbot) -> Tuple[str, float]:
    """Compute confidence level from top retrieval score (all scores normalised to [0,1])."""
    if top_score >= 0.75:
        return "HIGH", top_score
    elif top_score >= 0.6:
        return "MEDIUM", top_score
    elif top_score >= chatbot.min_confidence:
        return "LOW", top_score
    return "NONE", top_score


def _agent_to_rag_result(agent_result, chatbot: Chatbot) -> "RAGResult":
    try:
        confidence_level = (
            "HIGH" if agent_result.confidence >= 75
            else "MEDIUM" if agent_result.confidence >= 60
            else "LOW" if agent_result.confidence > 0
            else "NONE"
        )
        citations: List[Dict] = []
        if agent_result.protocol_cited:
            citations.append({
                "document_id": str(chatbot.id),
                "chunk_index": 0,
                "content_preview": agent_result.protocol_cited[:200],
                "score": round(agent_result.confidence / 100.0, 3),
                "source": "agent",
            })
        agent_block = {
            "mode": agent_result.mode,
            "phase": agent_result.phase,
            "confidence": agent_result.confidence,
            "danger_signs": agent_result.danger_signs,
            "working_diagnosis": agent_result.working_diagnosis,
            "protocol_cited": agent_result.protocol_cited,
            "document_section": agent_result.document_section,
            "handover_note": agent_result.handover_note,
            "session_id": agent_result.session_id,
            "turn_count": agent_result.turn_count,
            "is_clinical": agent_result.is_clinical,
            "degraded": agent_result.degraded,
            "degraded_reason": agent_result.degraded_reason,
        }
        return RAGResult(
            answer=agent_result.message,
            confidence_level=confidence_level,
            confidence_score=agent_result.confidence / 100.0,
            is_grounded=True,
            citations=citations,
            retrieval_time_ms=0,
            generation_time_ms=0,
            is_refusal=False,
            agent_data=agent_block,
        )
    except Exception as exc:
        logger.error("agent_to_rag_conversion_failure error=%s", exc)
        return RAGResult(
            answer=chatbot.fallback_message,
            confidence_level="NONE",
            confidence_score=0.0,
            is_grounded=False,
            citations=[],
            is_refusal=True,
        )


_ANAPHORA_RE = re.compile(
    r"\b(it|this|that|these|those|the\s+guide|the\s+scheme|the\s+topic|the\s+above|the\s+policy|the\s+same)\b",
    re.IGNORECASE,
)


async def _debit_chat_hiu(
    db: AsyncSession, chatbot: Chatbot, *, category: str, action: str, reference: Optional[str],
) -> Optional["RAGResult"]:
    """Meters one real chat turn — the actual highest-volume action this whole service
    performs, previously entirely unmetered (this public route has no API key to hang a debit
    off; the ORG that owns the chatbot is billed, not the anonymous website visitor, resolved
    directly from chatbot.organization_id, not from any caller-supplied identity).

    Returns None if the debit succeeded (caller proceeds normally), or a ready-to-return
    RAGResult if the balance is genuinely insufficient. On insufficient balance, the visitor
    sees the chatbot's own configured fallback_message — the same graceful degradation this
    engine already uses for an off-topic refusal above — never a raw billing error; a low
    balance is the org's own problem to see on their dashboard, not the anonymous visitor's."""
    from shared.hiu import HiuDailyAllowanceExhausted, HiuInsufficientBalance  # lazy: matches
    # this module's existing shared.* import convention (see _get_translation_mw's own lazy
    # shared.middleware import)

    try:
        await hiu_ledger.debit(
            db, str(chatbot.organization_id), "chatbots",
            category=category, action=action, reference=reference,
        )
        return None
    except (HiuInsufficientBalance, HiuDailyAllowanceExhausted):
        logger.info(
            "hiu_insufficient_balance chatbot_id=%s org_id=%s action=%s.%s — returning fallback_message",
            chatbot.id, chatbot.organization_id, category, action,
        )
        return RAGResult(
            answer=chatbot.fallback_message
            or "This assistant is temporarily unavailable. Please contact the organization.",
            confidence_level="NONE", confidence_score=0.0,
            is_grounded=True, citations=[], is_refusal=True,
        )


async def query_chatbot(
    db: AsyncSession,
    chatbot: Chatbot,
    user_query: str,
    session_id: Optional[str] = None,
    redis=None,
    conversation_id: Optional[uuid.UUID] = None,
    channel: str = "web",
) -> RAGResult:
    """
    Full RAG pipeline:
      1. Query classification
      2. HyDE embedding (optional)
      3. Hybrid retrieval (pgvector + tsvector + Qdrant)
      4. Confidence gating (normalised scores)
      5. Grounded generation
      6. Safety gates (security + integrity + NLI grounding)
    """
    # --- HIU metering ---
    # Set once, the first time this call actually debits — so if the agentic path below debits
    # then itself fails and falls back to plain RAG, the fallback doesn't debit a second time for
    # the same user message (one message, one charge, even across an internal failure/retry).
    hiu_charged = False

    # --- Agentic path ---
    if session_id and redis:
        try:
            insufficient = await _debit_chat_hiu(
                db, chatbot,
                category="clinical_intelligence", action="clinical_recommendation",
                reference=str(conversation_id) if conversation_id else session_id,
            )
            if insufficient is not None:
                return insufficient
            hiu_charged = True

            from app.services.agent_engine import process_agent_turn
            agent_result = await process_agent_turn(
                session_id=session_id,
                chatbot_id=str(chatbot.id),
                user_message=user_query,
                chatbot=chatbot,
                db=db,
                redis=redis,
                conversation_id=conversation_id,
                channel=channel,
            )
            return _agent_to_rag_result(agent_result, chatbot)
        except Exception as _agent_exc:
            logger.warning(
                "agent_engine_error chatbot_id=%s session_id=%s error=%s — falling back to RAG",
                chatbot.id, session_id, _agent_exc,
            )

    # --- Layer 1: Query Classification ---
    domain_kws = (chatbot.domain_keywords or {}).get("keywords", [])
    classification = classify_query(user_query, domain_kws)

    if classification["is_greeting"]:
        return RAGResult(
            answer=chatbot.welcome_message or "Hello! How can I help you today?",
            confidence_level="HIGH", confidence_score=1.0,
            is_grounded=True, citations=[],
        )
    if classification["is_thanks"]:
        lang = classification.get("detected_language", "en")
        answer = (
            "Babu damuwa! Idan kana da ƙarin tambayoyi, zan yi farin ciki da taimaka maka."
            if lang == "ha" else
            "You're welcome! Feel free to ask if you have more questions."
        )
        return RAGResult(answer=answer, confidence_level="HIGH", confidence_score=1.0,
                         is_grounded=True, citations=[])
    if classification["is_acknowledgment"]:
        lang = classification.get("detected_language", "en")
        answer = (
            "To! Akwai wani abu da zan iya taimaka maka?"
            if lang == "ha" else
            "Got it! Is there anything else I can help you with?"
        )
        return RAGResult(answer=answer, confidence_level="HIGH", confidence_score=1.0,
                         is_grounded=True, citations=[])
    if classification["is_farewell"]:
        lang = classification.get("detected_language", "en")
        answer = (
            "Sai an jima! Idan kana bukata, dawo a kowane lokaci."
            if lang == "ha" else
            "Goodbye! Don't hesitate to come back if you need help. Take care!"
        )
        return RAGResult(answer=answer, confidence_level="HIGH", confidence_score=1.0,
                         is_grounded=True, citations=[])
    if classification["is_offtopic"] and chatbot.strict_domain:
        return RAGResult(
            answer=chatbot.fallback_message or "I can only answer questions related to our domain.",
            confidence_level="NONE", confidence_score=0.0,
            is_grounded=True, citations=[], is_refusal=True,
        )

    # Real retrieval + generation is about to happen — meter it now, not any earlier: greetings/
    # thanks/acknowledgments/farewells/off-topic-refusals above all return before this point and
    # correctly cost nothing, since none of them do real retrieval or call an LLM.
    if not hiu_charged:
        insufficient = await _debit_chat_hiu(
            db, chatbot,
            category="enterprise_intelligence", action="ask_simple_question",
            reference=str(conversation_id) if conversation_id else session_id,
        )
        if insufficient is not None:
            return insufficient

    # --- Layer 2: Build retrieval query ---
    retrieval_query = user_query
    if conversation_id:
        _is_short = len(user_query.split()) <= 6
        _has_anaphora = bool(_ANAPHORA_RE.search(user_query))
        _is_self_contained = bool(re.match(
            r"(?i)^(what|how|where|when|why|who|can|do|does|is|are|will|should|could)\b",
            user_query.strip(),
        ))
        _needs_expansion = _has_anaphora or (_is_short and not _is_self_contained)
        if _needs_expansion:
            try:
                _expansion_history = await get_recent_messages(db, conversation_id, limit=3)
                if _expansion_history and _expansion_history[-1]["role"] == "user":
                    _expansion_history = _expansion_history[:-1]
                if _expansion_history:
                    _last_asst = next(
                        (m for m in reversed(_expansion_history) if m["role"] == "assistant"),
                        None,
                    )
                    if _last_asst and len(_last_asst["content"]) > 60:
                        retrieval_query = (
                            _last_asst["content"][:300] if _has_anaphora
                            else f"{_last_asst['content'][:200]} {user_query}"
                        )
            except Exception as _exp_err:
                logger.warning("query_expansion_failed: %s", _exp_err)

    retrieval_query = await _translate_query_to_english(retrieval_query)

    # --- HyDE: embed hypothetical answer (P4-3) ---
    hyde_embedding: Optional[List[float]] = None
    if settings.ENABLE_HYDE:
        hyde_embedding = await _generate_hyde_embedding(retrieval_query)

    retrieval_start = time.time()
    chunks = await hybrid_retrieve(
        db, chatbot, retrieval_query, top_k=chatbot.top_k,
        hyde_embedding=hyde_embedding,
    )
    retrieval_time_ms = int((time.time() - retrieval_start) * 1000)

    if not chunks:
        return RAGResult(
            answer=chatbot.fallback_message or "I don't have enough information to answer that.",
            confidence_level="NONE", confidence_score=0.0,
            is_grounded=True, citations=[],
            retrieval_time_ms=retrieval_time_ms, is_refusal=True,
        )

    # --- Layer 3: Confidence Gating ---
    top_score = max(c.score for c in chunks)
    confidence_level, confidence_score = compute_confidence(top_score, chatbot)

    if confidence_level == "NONE":
        return RAGResult(
            answer=chatbot.fallback_message or "I don't have enough information to answer accurately.",
            confidence_level="NONE", confidence_score=confidence_score,
            is_grounded=True, citations=[],
            retrieval_time_ms=retrieval_time_ms, is_refusal=True,
        )

    # --- Layer 4: Grounded Generation ---
    context_chunks = chunks[:settings.DEFAULT_MAX_CONTEXT_DOCS]
    context_parts = []
    for i, c in enumerate(context_chunks, 1):
        heading = f" ({c.section_heading})" if c.section_heading else ""
        # F1f: source tag removed from LLM context; kept only in citations dict
        context_parts.append(f"[{i}{heading}]\n{c.content}")
    context = "\n\n---\n\n".join(context_parts)

    persona = chatbot.system_prompt or ""
    system_prompt = GROUNDED_SYSTEM_PROMPT
    if persona:
        system_prompt = f"{persona}\n\n{GROUNDED_SYSTEM_PROMPT}"

    lang = classification.get("detected_language", "en")
    if lang == "ha":
        system_prompt += "\n\nLANGUAGE: The user is writing in Hausa. Respond entirely in Hausa."

    if channel == "voice":
        system_prompt += (
            "\n\nYou are responding via voice. Max 3 sentences. "
            "No lists, no markdown, no headers. One key point only."
        )

    user_prompt = (
        f"RETRIEVED CONTEXT:\n{context}\n\n"
        f"USER QUESTION: {user_query}\n\n"
        "Based ONLY on the context above, provide a helpful answer. "
        "If the context doesn't contain the needed information, say so clearly."
    )

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    # Inject conversation history
    if conversation_id:
        try:
            _history = await get_recent_messages(db, conversation_id, limit=7)
            if _history and _history[-1]["role"] == "user":
                _history = _history[:-1]
            if _history:
                _history_msgs = []
                for _m in _history:
                    _content = _m["content"]
                    if _m["role"] == "assistant" and len(_content) > 400:
                        _content = _content[:400] + "…"
                    _history_msgs.append({"role": _m["role"], "content": _content})
                messages = [messages[0]] + _history_msgs + [messages[1]]
        except Exception as _hist_err:
            logger.debug("history_injection_skipped: %s", _hist_err)

    # --- F1c: is_refusal initialised before retry loop ---
    is_refusal = False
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

            # Layer 5a: Security Filter
            is_safe, reason = check_response_security(answer)
            if not is_safe:
                logger.warning("security_filter_triggered reason=%s", reason)
                return RAGResult(
                    answer=chatbot.fallback_message,
                    confidence_level="NONE", confidence_score=0.0,
                    is_grounded=False, citations=[],
                    retrieval_time_ms=retrieval_time_ms,
                    generation_time_ms=int((time.time() - generation_start) * 1000),
                    is_refusal=True,
                )

            # Layer 5b: Integrity Check
            is_valid, reason = validate_response_integrity(answer)
            if not is_valid and attempt < max_retries:
                logger.info("integrity_check_failed attempt=%d reason=%s", attempt + 1, reason)
                continue

            # Layer 5c: Grounding Firewall
            if chatbot.enable_grounding:
                chunk_texts = [c.content for c in context_chunks]
                is_grounded, grounding_score, reason = check_grounding(answer, chunk_texts)
                if not is_grounded:
                    logger.warning("grounding_check_failed score=%.3f reason=%s", grounding_score, reason)
                    if grounding_score < 0.3:
                        answer = chatbot.fallback_message
                        is_refusal = True

                # Milestone 4 shadow measurement — fire-and-forget, sampled, never
                # awaited, so it cannot add latency or fail this request. Compares
                # NLI-with-reformat-retry against the real (term-overlap) decision
                # above for later analysis only. See splendid-conjuring-dream.md.
                if settings.SHADOW_NLI_GROUNDING and random.random() < settings.SHADOW_NLI_GROUNDING_SAMPLE_RATE:
                    asyncio.create_task(
                        shadow_check_nli_grounding(
                            answer, chunk_texts, (is_grounded, grounding_score, reason), chatbot_id=str(chatbot.id)
                        )
                    )

            break

        except Exception as exc:
            logger.error("llm_call_failed attempt=%d error=%s", attempt + 1, exc)
            if attempt == max_retries:
                answer = chatbot.fallback_message
                is_grounded = False

    generation_time_ms = int((time.time() - generation_start) * 1000)

    citations = []
    for c in chunks[:5]:
        citations.append({
            "document_id": str(c.document_id),
            "chunk_index": c.chunk_index,
            "content_preview": c.content[:200] + "..." if len(c.content) > 200 else c.content,
            "score": round(c.score, 3),
            "source": c.source,  # source tag in citations only, not in LLM context (F1f)
        })

    return RAGResult(
        answer=answer,
        confidence_level=confidence_level,
        confidence_score=confidence_score,
        is_grounded=is_grounded and grounding_score > 0.5,
        citations=citations,
        retrieval_time_ms=retrieval_time_ms,
        generation_time_ms=generation_time_ms,
        is_refusal=is_refusal,
    )
