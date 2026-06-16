"""
Health check endpoint — surfaces all subsystem states including Qdrant
write health via the INDEXING_PARTIAL document count.
"""

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models.document import Document, DocumentStatus
from app.schemas.common import HealthResponse

router = APIRouter(tags=["health"])


async def _check_qdrant() -> Dict[str, Any]:
    try:
        from app.services.rag_engine import _get_qdrant_client
        client = _get_qdrant_client()
        if client is None:
            return {"status": "unavailable", "collections": 0}
        colls = client.get_collections().collections
        return {"status": "ok", "collections": len(colls)}
    except Exception as exc:
        return {"status": "error", "detail": str(exc)[:120]}


async def _check_partial_docs(db: AsyncSession) -> int:
    """Return count of documents stuck in INDEXING_PARTIAL state."""
    try:
        row = await db.execute(
            select(func.count(Document.id)).where(
                Document.status == DocumentStatus.INDEXING_PARTIAL
            )
        )
        return row.scalar_one() or 0
    except Exception:
        return -1


@router.get("/health", response_model=HealthResponse)
async def health_check(db: AsyncSession = Depends(get_db)):
    db_status = "unavailable"
    try:
        await db.execute(text("SELECT 1"))
        db_status = "connected"
    except Exception:
        pass

    qdrant_info = await _check_qdrant()
    partial_docs = await _check_partial_docs(db)

    overall = "healthy"
    if db_status != "connected":
        overall = "degraded"
    elif qdrant_info["status"] not in ("ok",):
        overall = "degraded"
    elif partial_docs > 0:
        overall = "degraded"  # Qdrant write failures require attention

    return HealthResponse(
        status=overall,
        service="chatbot-platform",
        version="1.0.0",
        database=db_status,
        timestamp=datetime.now(timezone.utc),
        qdrant=qdrant_info,
        indexing_partial_docs=partial_docs,
    )
