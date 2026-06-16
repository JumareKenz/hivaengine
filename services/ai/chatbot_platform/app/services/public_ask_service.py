"""Orchestrator for the public ask gateway.

Coordinates:
  1. Clinical-intent pre-check (fast regex, zero LLM cost) — deflect hard
  2. Session load / create (30-min TTL, 20-turn cap, IP+UA bound)
  3. Mode routing:
       - tenant_code present AND public_facing  → scoped RAG via query_chatbot()
       - else                                   → general_handler.answer()
  4. Append turns to the session store
  5. Emit a single structured log line per request

Rate limiting is NOT done here — the router calls public_rate_limiter first,
so an abusive IP never reaches this module and never costs an LLM token.
"""

import logging
import time
import uuid
from dataclasses import dataclass
from typing import List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session
from app.models.chatbot import Chatbot, ChatbotStatus
from app.models.conversation import Conversation, MessageRole
from app.models.document import Document
from app.models.organization import Organization
from app.services.conversation_manager import save_message
from app.safety.clinical_classifier import detect_clinical_intent
from app.services import public_general_handler
from app.services.public_rate_limiter import hash_ip
from app.services.public_session_store import (
    Session,
    SessionTurn,
    append_turns,
    load_or_create,
)
from app.services.rag_engine import query_chatbot

logger = logging.getLogger(__name__)


CLINICAL_DEFLECTION = (
    "For clinical questions, please reach out through your state's HIVA "
    "WhatsApp channel — your state health agency or HMO can share the number. "
    "This public assistant only handles general information about HIVA and Hayok."
)


@dataclass
class PublicAnswer:
    answer: str
    mode: str                      # "general" | "scoped" | "clinical_deflect"
    tenant_code: Optional[str]
    sources: List[dict]
    session_id: str
    latency_ms: int


async def _resolve_public_tenant(
    db: AsyncSession, tenant_code: str,
) -> Tuple[Optional[Organization], Optional[Chatbot]]:
    """Look up an org by slug, enforcing is_active AND is_public_facing.

    Returns (org, chatbot) where chatbot is the first ACTIVE chatbot in that org.
    Returns (None, None) if the tenant is unknown, inactive, or not public.
    """
    org_res = await db.execute(
        select(Organization).where(
            Organization.slug == tenant_code,
            Organization.is_active.is_(True),
            Organization.is_public_facing.is_(True),
        )
    )
    org = org_res.scalar_one_or_none()
    if not org:
        return None, None

    bot_res = await db.execute(
        select(Chatbot)
        .where(
            Chatbot.organization_id == org.id,
            Chatbot.status == ChatbotStatus.ACTIVE,
        )
        .order_by(Chatbot.created_at.asc())
        .limit(1)
    )
    chatbot = bot_res.scalar_one_or_none()
    return org, chatbot


async def _scoped_answer(
    db: AsyncSession,
    chatbot: Chatbot,
    query: str,
) -> Tuple[str, List[dict], object]:
    """Run the existing RAG pipeline in a stateless, non-agentic configuration.

    session_id=None, redis=None deliberately — this skips the agentic clinical
    FSM path. Public visitors must never trigger the clinical agent without
    being authenticated (HIPAA-analogue risk surface).

    Returns (answer_text, sources, rag_result). The raw rag_result is returned
    so the caller can persist confidence/grounding metadata to the messages
    table without re-running retrieval.
    """
    rag = await query_chatbot(
        db, chatbot, query,
        session_id=None, redis=None,
        conversation_id=None, channel="public_ask",
    )

    # Best-effort filename resolution for citations (match rag pipeline's pattern
    # in app/api/v1/query.py). If lookup fails, fall back to preview-only.
    sources: List[dict] = []
    doc_ids = {
        c.get("document_id") for c in rag.citations
        if c.get("source") != "agent" and c.get("document_id")
    }
    filename_map: dict = {}
    if doc_ids:
        try:
            import uuid as _uuid
            rows = await db.execute(
                select(Document.id, Document.filename).where(
                    Document.id.in_([_uuid.UUID(d) for d in doc_ids])
                )
            )
            filename_map = {str(r[0]): r[1] for r in rows.fetchall()}
        except Exception as exc:
            logger.warning("public_ask scoped_citation_lookup_error=%s", exc)

    for c in rag.citations:
        sources.append({
            "filename": filename_map.get(c.get("document_id", ""), None),
            "chunk_index": c.get("chunk_index"),
            "content_preview": (c.get("content_preview") or "")[:240],
            "score": c.get("score"),
        })

    return rag.answer, sources, rag


async def _persist_scoped_turn(
    *,
    chatbot_id: uuid.UUID,
    public_session_id: str,
    query: str,
    answer_text: str,
    rag: object,
) -> None:
    """Best-effort persistence of a scoped public-ask turn to conversations/messages.

    Runs in its OWN database session (independent of the request session) and is
    fully wrapped so a persistence failure can never break the user-facing reply.
    Threads on external_user_id = "pub:<session>" so multi-turn public sessions
    map to a single conversation.

    Only scoped-mode turns are persisted: general-mode has no chatbot, and
    conversations.chatbot_id is NOT NULL. Public turns also live in Redis
    (30-min TTL) for in-session context; this adds the durable analytics copy.
    """
    external_user_id = f"pub:{public_session_id}"
    try:
        async with async_session() as db:
            existing = await db.execute(
                select(Conversation)
                .where(
                    Conversation.chatbot_id == chatbot_id,
                    Conversation.external_user_id == external_user_id,
                    Conversation.channel == "public_ask",
                )
                .order_by(Conversation.created_at.desc())
                .limit(1)
            )
            conv = existing.scalar_one_or_none()
            if conv is None:
                conv = Conversation(
                    chatbot_id=chatbot_id,
                    external_user_id=external_user_id,
                    channel="public_ask",
                )
                db.add(conv)
                await db.flush()

            await save_message(db, conv.id, MessageRole.USER, query)
            await save_message(
                db, conv.id, MessageRole.ASSISTANT, answer_text,
                confidence_level=getattr(rag, "confidence_level", None),
                confidence_score=getattr(rag, "confidence_score", None),
                is_grounded=getattr(rag, "is_grounded", None),
                citations_json=(
                    {"citations": rag.citations}
                    if getattr(rag, "citations", None) else None
                ),
                retrieval_time_ms=getattr(rag, "retrieval_time_ms", None),
                generation_time_ms=getattr(rag, "generation_time_ms", None),
            )
            await db.commit()
    except Exception as exc:  # never propagate — analytics must not break replies
        logger.warning("public_ask persist_error=%s", exc)


async def handle_query(
    *,
    db: AsyncSession,
    query: str,
    tenant_code: Optional[str],
    session_id: Optional[str],
    ip: str,
    user_agent: str,
) -> PublicAnswer:
    t_start = time.time()
    session: Session = await load_or_create(session_id, ip, user_agent)

    ip_h = hash_ip(ip)

    # ── 1. Clinical deflection (runs on every turn, both modes) ─────────────
    # Gate on the current query only — history_escalation in the shared
    # classifier is tuned for clinical chatbot contexts and over-triggers on
    # benign follow-ups when prior turns mention "healthcare/insurance".
    clinical = detect_clinical_intent(query, conversation_history=[])
    if clinical.is_clinical:
        latency_ms = int((time.time() - t_start) * 1000)
        await append_turns(
            session.session_id,
            [
                SessionTurn(role="user", content=query),
                SessionTurn(
                    role="assistant", content=CLINICAL_DEFLECTION,
                    mode="clinical_deflect", tenant_code=tenant_code,
                ),
            ],
        )
        logger.info(
            "public_ask mode=clinical_deflect tenant=%s ip_hash=%s "
            "latency_ms=%d session_id=%s outcome=deflected signals=%s",
            tenant_code or "-", ip_h, latency_ms,
            session.session_id[:8], ",".join(clinical.detected_signals[:3]),
        )
        return PublicAnswer(
            answer=CLINICAL_DEFLECTION,
            mode="clinical_deflect",
            tenant_code=tenant_code,
            sources=[],
            session_id=session.session_id,
            latency_ms=latency_ms,
        )

    # ── 2. Route: scoped vs general ─────────────────────────────────────────
    mode: str
    answer_text: str
    sources: List[dict] = []
    outcome = "ok"

    if tenant_code:
        org, chatbot = await _resolve_public_tenant(db, tenant_code)
        if not org or not chatbot:
            mode = "scoped"
            outcome = "tenant_not_public"
            latency_ms = int((time.time() - t_start) * 1000)
            logger.info(
                "public_ask mode=scoped tenant=%s ip_hash=%s latency_ms=%d "
                "session_id=%s outcome=%s",
                tenant_code, ip_h, latency_ms,
                session.session_id[:8], outcome,
            )
            raise TenantNotPublicError(tenant_code)
        rag = None
        try:
            answer_text, sources, rag = await _scoped_answer(db, chatbot, query)
        except Exception as exc:
            logger.error(
                "public_ask scoped_error tenant=%s ip_hash=%s error=%s",
                tenant_code, ip_h, exc,
            )
            answer_text = (
                "Sorry, I couldn't fetch an answer for this agency right now. "
                "Please try again shortly."
            )
            outcome = "scoped_error"
        mode = "scoped"

        # Durable analytics copy of the turn (best-effort; never breaks the reply).
        if outcome == "ok" and rag is not None:
            await _persist_scoped_turn(
                chatbot_id=chatbot.id,
                public_session_id=session.session_id,
                query=query,
                answer_text=answer_text,
                rag=rag,
            )
    else:
        answer_text, _ = await public_general_handler.answer(
            query, history=session.history,
        )
        mode = "general"

    # ── 3. Persist turns ────────────────────────────────────────────────────
    await append_turns(
        session.session_id,
        [
            SessionTurn(role="user", content=query),
            SessionTurn(
                role="assistant", content=answer_text,
                mode=mode, tenant_code=tenant_code,
            ),
        ],
    )

    latency_ms = int((time.time() - t_start) * 1000)
    logger.info(
        "public_ask mode=%s tenant=%s ip_hash=%s latency_ms=%d "
        "session_id=%s outcome=%s citations=%d",
        mode, tenant_code or "-", ip_h, latency_ms,
        session.session_id[:8], outcome, len(sources),
    )

    return PublicAnswer(
        answer=answer_text,
        mode=mode,
        tenant_code=tenant_code,
        sources=sources,
        session_id=session.session_id,
        latency_ms=latency_ms,
    )


class TenantNotPublicError(Exception):
    """Raised when tenant_code is unknown, inactive, or not opted in to public."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code
