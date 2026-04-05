"""
RAG engine: hybrid retrieval + grounded generation with 5-layer safety.

Pipeline:
  Query → Classify → Hybrid Retrieve (pgvector + tsvector + Qdrant via RRF)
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
from app.services.conversation_manager import get_recent_messages
from app.services.embedding_service import embed_query
from app.services.llm_client import call_llm

logger = logging.getLogger(__name__)

# ── Non-English detection for pre-retrieval translation ──────────────────────
# These patterns cover the most common cases; they only fire for clearly
# non-English text.  False-negative (misses a Hausa query) is safe: the query
# goes to the English KB untranslated and will still retrieve via embedding
# similarity.  False-positive is also safe: translate_to_english returns the
# text unchanged if the model decides it is already English.

_NON_ENGLISH_RE = re.compile(
    # Hausa: health-specific + common function words
    r"\b(sannu|nagode|na\s*gode|lafiya|menene|wane|yaya|ina|haihuwa|asibiti|"
    r"mahaifa|mafitsari|likita|magani|jini|zubar|ciwon|wata|mutum|gida|"
    r"kula|bayan|biyu|suka|zai|ake|kuke|sai)\b"
    # Yoruba diacritics (ẹ ọ ṣ)
    r"|[ẹọṣẸỌṢ]"
    # Igbo diacritics (ụ ị)
    r"|[ụịṅỤỊ]"
    # Fulfulde diacritics (ɗ ŋ ɓ ƴ)
    r"|[ɗŋɓƴɗŊɓƳ]",
    re.IGNORECASE,
)

_ARABIC_RE = re.compile(r"[\u0600-\u06ff]")


async def _translate_query_to_english(query: str) -> str:
    """
    Translate a non-English query to English before embedding / keyword search.

    - Runs a fast regex check first: no Groq call for English-only input.
    - On Groq failure, returns the original query (graceful degradation).
    - Called just before hybrid_retrieve() so the English KB is always queried
      with English terms, regardless of which path (REST / WebSocket) reached
      query_chatbot().
    """
    if not (_NON_ENGLISH_RE.search(query) or _ARABIC_RE.search(query)):
        return query  # fast path — already English, zero API calls

    # Determine source language for the Groq prompt.
    from app.safety.query_classifier import detect_language as _clf_detect
    detected = _clf_detect(query)      # "ha" | "en" — use classifier's quick check
    if detected == "en":
        detected = "ha"                # regex fired but classifier unsure → assume Hausa

    try:
        from shared.middleware.translation import TranslationMiddleware
        if settings.GROQ_API_KEY:
            _mw = TranslationMiddleware(groq_api_key=settings.GROQ_API_KEY)
            translated = await _mw.translate_to_english(query, detected)
            logger.info(
                "retrieval_query_translated lang=%s len_in=%d len_out=%d",
                detected, len(query), len(translated),
            )
            return translated
    except Exception as exc:
        logger.warning("retrieval_translation_failed lang=%s error=%s — using original", detected, exc)

    return query


# Import Qdrant client for state-based chatbot retrieval
try:
    from qdrant_client import QdrantClient
    from qdrant_client.models import SearchParams, Filter, FieldCondition, MatchValue
    QDRANT_AVAILABLE = True
except ImportError:
    QDRANT_AVAILABLE = False
    logger.warning("Qdrant client not available, state-based retrieval disabled")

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
- Banned phrases: "the document says", "the documents say", "what you provided states", "according to what you shared", "the provided documents contain", "based on what was provided", "the context states", "as per the document".
- Correct register: "Under NHIS, employees contribute..." — state the fact directly.

FORMATTING:
- Write in plain prose. Do not use bullet points or numbered lists unless the answer contains five or more genuinely distinct items that cannot be expressed naturally as a sentence.
- Do not use bold headers. Headers are not appropriate for conversational or explanatory answers.
- If the same point can be made in one sentence instead of three, use one sentence.
- When the context is insufficient, say so in plain language (e.g. "That detail isn't covered here" or "There's no information on that in what's available") — not in formal refusal language.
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
    source: str = "pgvector"  # Track source for debugging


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


async def _retrieve_from_qdrant(
    org_id: uuid.UUID,
    chatbot_id: uuid.UUID,
    query: str,
    query_embedding: List[float],
    top_k: int = 7,
) -> List[RetrievedChunk]:
    """
    Retrieve chunks from Qdrant vector store for state-based chatbots.
    Collection naming: state_{org_id}
    """
    if not QDRANT_AVAILABLE:
        return []
    
    collection_name = f"state_{org_id}"
    
    try:
        client = QdrantClient(host=settings.QDRANT_HOST, port=settings.QDRANT_PORT)
        
        # Check if collection exists
        try:
            client.get_collection(collection_name)
        except Exception as e:
            logger.debug(f"Qdrant collection {collection_name} not found: {e}")
            return []
        
        # Search Qdrant with payload filter for chatbot_id
        results = client.search(
            collection_name=collection_name,
            query_vector=query_embedding,
            limit=top_k * 2,
            query_filter=Filter(
                must=[
                    FieldCondition(
                        key="chatbot_id",
                        match=MatchValue(value=str(chatbot_id))
                    )
                ]
            ),
            with_payload=True,
            score_threshold=0.0,  # Return all results, filter by score later
        )
        
        chunks = []
        for result in results:
            payload = result.payload or {}
            chunks.append(RetrievedChunk(
                chunk_id=uuid.UUID(result.id) if len(result.id) == 36 else uuid.uuid4(),
                document_id=uuid.UUID(payload.get("document_id", str(uuid.uuid4()))),
                content=payload.get("text", ""),
                score=float(result.score),
                chunk_index=payload.get("chunk_index", 0),
                source="qdrant",
            ))
        
        logger.info(f"Qdrant retrieval for {collection_name}: {len(chunks)} chunks")
        return chunks
        
    except Exception as e:
        logger.error(f"Qdrant retrieval failed for {collection_name}: {e}")
        return []


async def hybrid_retrieve(
    db: AsyncSession,
    chatbot: Chatbot,  # Changed from chatbot_id to full chatbot object
    query: str,
    top_k: int = 7,
    dense_weight: float = 0.7,
    sparse_weight: float = 0.3,
    qdrant_weight: float = 0.5,  # Weight for Qdrant results in fusion
) -> List[RetrievedChunk]:
    """
    Hybrid retrieval: pgvector + tsvector + Qdrant (for state chatbots).
    Results fused via Reciprocal Rank Fusion (RRF).
    """
    query_embedding = embed_query(query).tolist()
    chatbot_id = chatbot.id
    
    # --- PostgreSQL Retrieval (pgvector cosine distance) ---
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

    # --- PostgreSQL Sparse Retrieval (tsvector) ---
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

    # --- Qdrant Retrieval (for state-based chatbots) ---
    qdrant_chunks = []
    if QDRANT_AVAILABLE and chatbot.organization_id:
        qdrant_chunks = await _retrieve_from_qdrant(
            org_id=chatbot.organization_id,
            chatbot_id=chatbot_id,
            query=query,
            query_embedding=query_embedding,
            top_k=top_k,
        )

    # --- RRF Fusion with three sources ---
    rrf_scores: Dict[str, float] = defaultdict(float)
    chunk_map: Dict[str, RetrievedChunk] = {}
    similarity_scores: Dict[str, float] = {}
    k = 60  # RRF constant

    # PostgreSQL dense results
    for rank, row in enumerate(dense_rows):
        cid = str(row.id)
        rrf_scores[cid] += dense_weight / (k + rank + 1)
        if cid not in chunk_map:
            chunk_map[cid] = RetrievedChunk(
                chunk_id=row.id, document_id=row.document_id,
                content=row.content, score=row.score,
                section_heading=row.section_heading,
                page_number=row.page_number, chunk_index=row.chunk_index,
                source="pgvector",
            )
            similarity_scores[cid] = row.score

    # PostgreSQL sparse results
    for rank, row in enumerate(sparse_rows):
        cid = str(row.id)
        rrf_scores[cid] += sparse_weight / (k + rank + 1)
        if cid not in chunk_map:
            chunk_map[cid] = RetrievedChunk(
                chunk_id=row.id, document_id=row.document_id,
                content=row.content, score=row.score,
                section_heading=row.section_heading,
                page_number=row.page_number, chunk_index=row.chunk_index,
                source="tsvector",
            )
            similarity_scores[cid] = row.score

    # Qdrant results (use content hash as ID since Qdrant uses MD5 hash)
    for rank, chunk in enumerate(qdrant_chunks):
        # Create stable ID from content for deduplication
        cid = f"qdrant_{hash(chunk.content) % 1000000000}"
        rrf_scores[cid] += qdrant_weight / (k + rank + 1)
        if cid not in chunk_map:
            chunk_map[cid] = chunk
            similarity_scores[cid] = chunk.score

    # Sort by fused RRF score and take top_k
    sorted_ids = sorted(rrf_scores, key=rrf_scores.get, reverse=True)[:top_k]
    results = []
    for cid in sorted_ids:
        chunk = chunk_map[cid]
        chunk.score = similarity_scores.get(cid, 0.0)
        results.append(chunk)

    logger.info(f"Hybrid retrieval: pgvector={len(dense_rows)}, tsvector={len(sparse_rows)}, qdrant={len(qdrant_chunks)}, final={len(results)}")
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


def _agent_to_rag_result(agent_result, chatbot: Chatbot) -> RAGResult:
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


async def query_chatbot(
    db: AsyncSession,
    chatbot: Chatbot,
    user_query: str,
    session_id: Optional[str] = None,
    redis=None,
    conversation_id: Optional[uuid.UUID] = None,
) -> RAGResult:
    """
    Full RAG pipeline for a chatbot query.

    1. Query classification
    2. Hybrid retrieval (pgvector + tsvector + Qdrant)
    3. Confidence gating
    4. Grounded generation
    5. Safety gates (security, integrity, grounding)
    """
    if session_id and redis:
        try:
            from app.services.agent_engine import process_agent_turn
            agent_result = await process_agent_turn(
                session_id=session_id,
                chatbot_id=str(chatbot.id),
                user_message=user_query,
                chatbot=chatbot,
                db=db,
                redis=redis,
                conversation_id=conversation_id,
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
        answer = chatbot.welcome_message or "Hello! How can I help you today?"
        return RAGResult(
            answer=answer,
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
        return RAGResult(
            answer=answer,
            confidence_level="HIGH", confidence_score=1.0,
            is_grounded=True, citations=[],
        )

    if classification["is_acknowledgment"]:
        lang = classification.get("detected_language", "en")
        answer = (
            "To! Akwai wani abu da zan iya taimaka maka?"
            if lang == "ha" else
            "Got it! Is there anything else I can help you with?"
        )
        return RAGResult(
            answer=answer,
            confidence_level="HIGH", confidence_score=1.0,
            is_grounded=True, citations=[],
        )

    if classification["is_farewell"]:
        lang = classification.get("detected_language", "en")
        answer = (
            "Sai an jima! Idan kana bukata, dawo a kowane lokaci."
            if lang == "ha" else
            "Goodbye! Don't hesitate to come back if you need help. Take care!"
        )
        return RAGResult(
            answer=answer,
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

    # --- Layer 2: Hybrid Retrieval (now includes Qdrant) ---
    # Expand short or anaphoric queries using recent conversation context so the
    # retriever can resolve pronouns like "it", "the guide", "the scheme", etc.
    #
    # NOTE: query.py saves the user message to DB *before* calling query_chatbot(),
    # so get_recent_messages() would include the current user turn as its last entry.
    # We always strip the final "user" message to avoid feeding the current question
    # back as expansion context (which would reinforce misleading keywords).
    retrieval_query = user_query
    if conversation_id:
        _is_short = len(user_query.split()) <= 6
        _has_anaphora = bool(_ANAPHORA_RE.search(user_query))
        if _is_short or _has_anaphora:
            try:
                _expansion_history = await get_recent_messages(db, conversation_id, limit=3)
                # Drop the current user message (last entry, already in user_query)
                if _expansion_history and _expansion_history[-1]["role"] == "user":
                    _expansion_history = _expansion_history[:-1]
                if _expansion_history:
                    _last_asst = next(
                        (m for m in reversed(_expansion_history) if m["role"] == "assistant"),
                        None,
                    )
                    if _last_asst:
                        if _has_anaphora:
                            retrieval_query = _last_asst["content"][:300]
                        else:
                            retrieval_query = f"{_last_asst['content'][:200]} {user_query}"
            except Exception as _exp_err:
                logger.warning("Query expansion failed: %s", _exp_err)

    # Translate non-English retrieval queries to English so the English-only KB
    # can match them.  When the translation middleware is working correctly this
    # is already English (no Groq call).  When called from the WebSocket path or
    # when the middleware is absent this is the sole translation step.
    retrieval_query = await _translate_query_to_english(retrieval_query)

    retrieval_start = time.time()
    chunks = await hybrid_retrieve(db, chatbot, retrieval_query, top_k=chatbot.top_k)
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
    context_chunks = chunks[:settings.DEFAULT_MAX_CONTEXT_DOCS]
    context_parts = []
    for i, c in enumerate(context_chunks, 1):
        heading = f" ({c.section_heading})" if c.section_heading else ""
        source_tag = f"[{c.source}]"  # Track source for debugging
        context_parts.append(f"[{i}{heading}] {source_tag}\n{c.content}")
    context = "\n\n---\n\n".join(context_parts)

    persona = chatbot.system_prompt or ""
    system_prompt = GROUNDED_SYSTEM_PROMPT
    if persona:
        system_prompt = f"{persona}\n\n{GROUNDED_SYSTEM_PROMPT}"

    lang = classification.get("detected_language", "en")
    if lang == "ha":
        system_prompt += "\n\nLANGUAGE: The user is writing in Hausa. Respond entirely in Hausa."

    user_prompt = f"""RETRIEVED CONTEXT:
{context}

USER QUESTION: {user_query}

Based ONLY on the context above, provide a helpful answer. If the context doesn't contain the needed information, say so clearly."""

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    # Inject prior conversation turns so the LLM can resolve follow-up references.
    # History is inserted between the system prompt and the current user prompt,
    # with assistant turns truncated to avoid bloating the context window.
    #
    # NOTE: query.py saves the user message to DB *before* calling query_chatbot(),
    # so get_recent_messages() includes the current user turn as its last entry.
    # We drop it — it's already present as USER QUESTION in user_prompt, and
    # including it twice confuses the LLM about conversation ordering.
    if conversation_id:
        try:
            _history = await get_recent_messages(db, conversation_id, limit=7)
            # Drop current user message (already in user_prompt as USER QUESTION)
            if _history and _history[-1]["role"] == "user":
                _history = _history[:-1]
            if _history:
                _history_msgs = []
                for _m in _history:
                    _content = _m["content"]
                    if _m["role"] == "assistant" and len(_content) > 400:
                        _content = _content[:400] + "…"
                    _history_msgs.append({"role": _m["role"], "content": _content})
                # [system, ...history..., current_user_prompt]
                messages = [messages[0]] + _history_msgs + [messages[1]]
        except Exception as _hist_err:
            logger.debug("History injection skipped: %s", _hist_err)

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
                if not is_grounded:
                    logger.warning("Grounding check failed: %s", reason)
                    if grounding_score < 0.3:
                        answer = chatbot.fallback_message
                        is_refusal = True
                    # Otherwise, proceed with the answer but mark as potentially ungrounded

            break  # Success, exit retry loop

        except Exception as e:
            logger.error("LLM call failed (attempt %d): %s", attempt + 1, e)
            if attempt == max_retries:
                answer = chatbot.fallback_message
                is_grounded = False

    generation_time_ms = int((time.time() - generation_start) * 1000)

    # Build citations from chunks
    citations = []
    for c in chunks[:5]:  # Top 5 chunks as citations
        citations.append({
            "document_id": str(c.document_id),
            "chunk_index": c.chunk_index,
            "content_preview": c.content[:200] + "..." if len(c.content) > 200 else c.content,
            "score": round(c.score, 3),
            "source": c.source,  # Include source for debugging
        })

    return RAGResult(
        answer=answer,
        confidence_level=confidence_level,
        confidence_score=confidence_score,
        is_grounded=is_grounded and grounding_score > 0.5,
        citations=citations,
        retrieval_time_ms=retrieval_time_ms,
        generation_time_ms=generation_time_ms,
        is_refusal=is_refusal if 'is_refusal' in locals() else False,
    )
