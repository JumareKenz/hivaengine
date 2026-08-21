"""Document upload and management endpoints (Org Admin) — Hivadox document-chat capability."""

import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_scoped_org
from app.core.config import settings
from app.models.chatbot import Chatbot
from app.models.document import Document, DocumentStatus
from app.models.organization import Organization
from app.schemas.common import PaginatedResponse
from app.schemas.document import DocumentResponse
from app.services.document_processor import SUPPORTED_TYPES, compute_file_hash

router = APIRouter(prefix="/chatbots/{chatbot_id}/documents", tags=["documents"])

# A "documents"-scoped key (optionally further restricted to one chatbot_id) authorizes every
# route in this router — the Hivadox document-chat surface.
# Real per-action HIU costs: upload/reprocess actually run the OCR+chunk+embed pipeline
# (Document Intelligence's extract_structured_data); list/get/delete are metadata reads/CRUD
# around already-processed documents, not themselves an AI-consumption action — floor tier.
_require_documents_ingest = require_scoped_org(
    "documents", hiu_category="document_intelligence", hiu_action="extract_structured_data",
)
_require_documents_crud = require_scoped_org(
    "documents", hiu_category="enterprise_intelligence", hiu_action="ask_simple_question",
)


async def _get_org_chatbot(chatbot_id: uuid.UUID, org: Organization, db: AsyncSession) -> Chatbot:
    result = await db.execute(
        select(Chatbot).where(Chatbot.id == chatbot_id, Chatbot.organization_id == org.id)
    )
    chatbot = result.scalar_one_or_none()
    if not chatbot:
        raise HTTPException(status_code=404, detail="Chatbot not found")
    return chatbot


@router.post("", response_model=DocumentResponse, status_code=201)
async def upload_document(
    chatbot_id: uuid.UUID,
    file: UploadFile = File(...),
    org: Organization = Depends(_require_documents_ingest),
    db: AsyncSession = Depends(get_db),
):
    chatbot = await _get_org_chatbot(chatbot_id, org, db)

    # Validate content type
    if file.content_type not in SUPPORTED_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported file type: {file.content_type}. Supported: {list(SUPPORTED_TYPES.keys())}",
        )

    # Read file
    content = await file.read()
    file_size = len(content)
    if file_size > settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"File too large (max {settings.MAX_UPLOAD_SIZE_MB}MB)")

    file_hash = compute_file_hash(content)

    # Check for duplicate
    existing = await db.execute(
        select(Document).where(
            Document.chatbot_id == chatbot.id,
            Document.file_hash == file_hash,
            Document.status != DocumentStatus.FAILED,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Duplicate document (same content already uploaded)")

    doc = Document(
        chatbot_id=chatbot.id,
        filename=file.filename or "unnamed",
        content_type=file.content_type,
        file_size=file_size,
        file_hash=file_hash,
    )
    db.add(doc)
    await db.commit()
    await db.refresh(doc)

    # Process document inline (synchronous)
    # Celery can be added later for background processing at scale
    from app.services.document_processor import process_document
    try:
        await process_document(str(doc.id), content)
        await db.refresh(doc)
    except Exception as e:
        import logging
        logging.getLogger(__name__).error("Document processing failed: %s", e)
        await db.refresh(doc)

    return doc


@router.get("", response_model=PaginatedResponse[DocumentResponse])
async def list_documents(
    chatbot_id: uuid.UUID,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    org: Organization = Depends(_require_documents_crud),
    db: AsyncSession = Depends(get_db),
):
    await _get_org_chatbot(chatbot_id, org, db)

    count_query = select(func.count(Document.id)).where(Document.chatbot_id == chatbot_id)
    total = (await db.execute(count_query)).scalar()

    result = await db.execute(
        select(Document)
        .where(Document.chatbot_id == chatbot_id)
        .order_by(Document.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )

    return PaginatedResponse(
        items=result.scalars().all(),
        total=total,
        page=page,
        page_size=page_size,
        pages=(total + page_size - 1) // page_size,
    )


@router.get("/{doc_id}", response_model=DocumentResponse)
async def get_document(
    chatbot_id: uuid.UUID,
    doc_id: uuid.UUID,
    org: Organization = Depends(_require_documents_crud),
    db: AsyncSession = Depends(get_db),
):
    await _get_org_chatbot(chatbot_id, org, db)
    result = await db.execute(
        select(Document).where(Document.id == doc_id, Document.chatbot_id == chatbot_id)
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc


@router.delete("/{doc_id}", status_code=204)
async def delete_document(
    chatbot_id: uuid.UUID,
    doc_id: uuid.UUID,
    org: Organization = Depends(_require_documents_crud),
    db: AsyncSession = Depends(get_db),
):
    await _get_org_chatbot(chatbot_id, org, db)
    result = await db.execute(
        select(Document).where(Document.id == doc_id, Document.chatbot_id == chatbot_id)
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    await db.delete(doc)  # CASCADE deletes chunks
    await db.commit()


@router.post("/{doc_id}/reprocess", response_model=DocumentResponse)
async def reprocess_document(
    chatbot_id: uuid.UUID,
    doc_id: uuid.UUID,
    org: Organization = Depends(_require_documents_ingest),
    db: AsyncSession = Depends(get_db),
):
    await _get_org_chatbot(chatbot_id, org, db)
    result = await db.execute(
        select(Document).where(Document.id == doc_id, Document.chatbot_id == chatbot_id)
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    # Reset status
    doc.status = DocumentStatus.PENDING
    doc.chunk_count = 0
    doc.error_message = None
    await db.commit()
    await db.refresh(doc)

    # Re-dispatch processing (would need stored file content — placeholder)
    try:
        from app.tasks.document_tasks import reprocess_document_task
        reprocess_document_task.delay(str(doc.id))
    except Exception:
        pass

    return doc
