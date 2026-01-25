"""
Router factory for state/provider knowledge bases.

Routes through CustomerAgent for evidence-first responses.

Creates FastAPI routers with endpoints for:
- /ask - Query with optional citations
- /stream - Streaming (compatibility layer)
- /health - Health check
"""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from app.state_kb.registry import require_kb
from app.state_kb.store import get_or_create_collection
from app.state_kb.service import state_kb_service

logger = logging.getLogger(__name__)


def build_kb_router(*, kb_id: str, prefix: str, tag: str) -> APIRouter:
    """
    Build a FastAPI router for a knowledge base.

    Args:
        kb_id: Knowledge base identifier (e.g., 'zamfara')
        prefix: URL prefix (e.g., '/states/zamfara')
        tag: OpenAPI tag

    Returns:
        Configured APIRouter with /ask, /stream, /health endpoints
    """
    kb = require_kb(kb_id)
    router = APIRouter(prefix=prefix, tags=[tag])

    @router.post("/ask")
    async def ask_kb(
        payload: dict,
        include_citations: bool = Query(default=False, description="Include citations"),
    ):
        """
        Query the knowledge base.

        Request body:
        {
            "query": "user question",
            "session_id": "optional",
            "top_k": 5
        }

        Returns (legacy by default):
        {
            "answer": "...",
            "session_id": "...",
            "kb_id": "...",
            "kb_name": "..."
        }

        With include_citations=true, adds:
        {
            "citations": [...],
            "confidence": "high|medium|low|none",
            "confidence_score": 0.0-1.0,
            "is_grounded": true,
            "is_refusal": false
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

            logger.info(f"Query for kb={kb.kb_id}, session={session_id}")

            # Use CustomerAgent
            from app.agents.customer_agent import get_customer_agent

            agent = get_customer_agent(kb.kb_id, kb.display_name)
            response = await agent.process(
                query=user_query,
                session_id=session_id,
                top_k=top_k,
            )

            if include_citations:
                return response.to_full_dict()
            else:
                return response.to_legacy_dict()

        except Exception as e:
            logger.error(f"Error in ask_kb for {kb.kb_id}: {e}", exc_info=True)
            return JSONResponse(
                {
                    "error": str(e),
                    "session_id": payload.get("session_id", "unknown"),
                    "kb_id": kb.kb_id,
                    "kb_name": kb.display_name,
                },
                status_code=500
            )

    @router.post("/stream")
    async def stream_kb(payload: dict):
        """Streaming endpoint (compatibility). Same as /ask."""
        return await ask_kb(payload, include_citations=False)

    @router.get("/health")
    async def health_check():
        """Health check for the knowledge base."""
        try:
            collection = get_or_create_collection(kb.kb_id)
            collection_count = collection.count()
            cache_stats = state_kb_service.get_cache_stats()

            status = "healthy" if collection_count > 0 else "unhealthy"

            return {
                "status": status,
                "kb_id": kb.kb_id,
                "kb_name": kb.display_name,
                "collection_count": collection_count,
                "cache_stats": cache_stats,
            }
        except Exception as e:
            logger.error(f"Health check error for {kb.kb_id}: {e}", exc_info=True)
            return JSONResponse(
                {
                    "status": "unhealthy",
                    "kb_id": kb.kb_id,
                    "kb_name": kb.display_name,
                    "error": str(e),
                },
                status_code=500
            )

    return router
