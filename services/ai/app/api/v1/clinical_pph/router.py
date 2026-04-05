"""
FastAPI router for Clinical PPH knowledge base.

Routes through PPHClinicalAgent for evidence-first, zero-hallucination responses.

Endpoints:
- /ask - Query with citations and confidence
- /stream - Streaming (compatibility layer)
- /health - Health check
"""

from __future__ import annotations

import logging
import uuid
from typing import Optional

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from clinical_pph.store import get_collection_count
from clinical_pph.service import clinical_pph_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/clinical-pph", tags=["clinical-pph"])

# ── Translation middleware (lazy init) ────────────────────────────────────────

_translation_mw = None


def _get_translation_mw():
    global _translation_mw
    if _translation_mw is None:
        try:
            from shared.middleware.translation import TranslationMiddleware
            from app.core.config import settings
            if settings.GROQ_API_KEY:
                _translation_mw = TranslationMiddleware(
                    groq_api_key=settings.GROQ_API_KEY,
                    redis_client=None,
                )
        except Exception as exc:
            logger.warning("Translation middleware unavailable: %s", exc)
    return _translation_mw

KB_ID = "clinical_pph"
KB_DISPLAY_NAME = "Clinical PPH (Postpartum Hemorrhage)"


@router.post("/ask")
async def ask_clinical_pph(
    payload: dict,
    include_citations: bool = Query(default=True, description="Include citations in response (enabled by default for clinical)"),
):
    """
    Query the Clinical PPH knowledge base.

    Request body:
    {
        "query": "user question",
        "session_id": "optional session id",
        "top_k": 5  // optional
    }

    Returns (legacy format by default):
    {
        "answer": "response text",
        "session_id": "session id",
        "kb_id": "clinical_pph",
        "kb_name": "Clinical PPH (Postpartum Hemorrhage)"
    }

    With include_citations=true, also returns:
    {
        "citations": [...],
        "confidence": "high|medium|low|none",
        "confidence_score": 0.0-1.0,
        "is_grounded": true,
        "is_refusal": false,
        "evidence_count": int
    }
    """
    try:
        user_query = (payload.get("query") or "").strip()
        session_id = payload.get("session_id") or str(uuid.uuid4())
        top_k = int(payload.get("top_k") or 5)

        if not user_query:
            return JSONResponse(
                {"answer": "Please provide a query.", "session_id": session_id},
                status_code=400
            )

        logger.info(f"Clinical PPH query: session={session_id}, len={len(user_query)}")

        # Use agent for processing
        from app.agents.clinical_pph_agent import get_pph_clinical_agent

        agent = get_pph_clinical_agent()

        # ── Translation sandwich ──────────────────────────────────────────────
        mw = _get_translation_mw()
        inner_response_holder: list = [None]

        async def _pph_service_fn(translated_query: str) -> str:
            inner_response_holder[0] = await agent.process(
                query=translated_query,
                session_id=session_id,
                top_k=top_k,
            )
            return inner_response_holder[0].answer

        if mw:
            tr = await mw.process(
                session_id=session_id,
                user_message=user_query,
                service_fn=_pph_service_fn,
            )
            response = inner_response_holder[0]
            response.answer = tr.response_translated
        else:
            response = await agent.process(
                query=user_query,
                session_id=session_id,
                top_k=top_k,
            )

        # Return appropriate format based on flag
        if include_citations:
            return response.to_full_dict()
        else:
            return response.to_legacy_dict()

    except Exception as e:
        logger.error(f"Error in ask_clinical_pph: {e}", exc_info=True)
        return JSONResponse(
            {
                "error": str(e),
                "session_id": payload.get("session_id", "unknown"),
                "kb_id": KB_ID,
                "kb_name": KB_DISPLAY_NAME,
            },
            status_code=500
        )


@router.post("/stream")
async def stream_clinical_pph(payload: dict):
    """
    Streaming endpoint (compatibility layer).

    Currently returns JSON (non-streaming). Same as /ask.
    """
    return await ask_clinical_pph(payload, include_citations=False)


@router.get("/health")
async def health_check():
    """
    Health check endpoint.

    Returns:
    {
        "status": "healthy" | "unhealthy",
        "kb_id": "clinical_pph",
        "kb_name": "...",
        "collection_count": int,
        "cache_stats": {...}
    }
    """
    try:
        collection_count = get_collection_count()
        cache_stats = clinical_pph_service.get_cache_stats()

        status = "healthy" if collection_count > 0 else "unhealthy"

        return {
            "status": status,
            "kb_id": KB_ID,
            "kb_name": KB_DISPLAY_NAME,
            "collection_count": collection_count,
            "cache_stats": cache_stats,
        }
    except Exception as e:
        logger.error(f"Health check error: {e}", exc_info=True)
        return JSONResponse(
            {
                "status": "unhealthy",
                "kb_id": KB_ID,
                "kb_name": KB_DISPLAY_NAME,
                "error": str(e),
            },
            status_code=500
        )
