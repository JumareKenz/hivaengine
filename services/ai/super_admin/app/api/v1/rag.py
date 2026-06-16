"""RAG / Qdrant collection management."""

import uuid
from typing import List

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, require_super_admin
from app.core.audit_middleware import write_audit_log
from app.models.super_admin import SuperAdmin
from app.schemas.rag import (
    CollectionInfo,
    CollectionsResponse,
    CreateCollectionRequest,
    DeletePointsRequest,
    SearchRequest,
    UploadDocumentResponse,
)
from app.services import qdrant_service as qs

router = APIRouter(prefix="/rag", tags=["rag"])


@router.get("/collections", response_model=CollectionsResponse)
async def list_collections(admin: SuperAdmin = Depends(require_super_admin)):
    cols = qs.list_collections()
    return CollectionsResponse(
        collections=[CollectionInfo(**c) for c in cols],
        total=len(cols),
    )


@router.get("/collections/{collection_name}", response_model=CollectionInfo)
async def get_collection(
    collection_name: str,
    admin: SuperAdmin = Depends(require_super_admin),
):
    cols = {c["name"]: c for c in qs.list_collections()}
    if collection_name not in cols:
        raise HTTPException(status_code=404, detail="Collection not found")
    return CollectionInfo(**cols[collection_name])


@router.post("/collections", status_code=201)
async def create_collection(
    body: CreateCollectionRequest,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    try:
        qs.create_collection(body.name, body.vector_size, body.distance)
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    await write_audit_log(
        db, "CREATE_QDRANT_COLLECTION", "rag_collection", "POST",
        "/api/v1/admin/rag/collections",
        resource_id=body.name,
        new_value={"name": body.name, "vector_size": body.vector_size},
    )
    return {"message": f"Collection '{body.name}' created", "name": body.name}


@router.delete("/collections/{collection_name}", status_code=204)
async def delete_collection(
    collection_name: str,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    cols = {c["name"] for c in qs.list_collections()}
    if collection_name not in cols:
        raise HTTPException(status_code=404, detail="Collection not found")
    qs.delete_collection(collection_name)
    await write_audit_log(
        db, "DELETE_QDRANT_COLLECTION", "rag_collection", "DELETE",
        f"/api/v1/admin/rag/collections/{collection_name}",
        resource_id=collection_name,
    )


@router.post("/collections/{collection_name}/upload", response_model=UploadDocumentResponse)
async def upload_document(
    collection_name: str,
    file: UploadFile = File(...),
    chunk_size: int = Form(default=1000),
    chunk_overlap: int = Form(default=150),
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    cols = {c["name"] for c in qs.list_collections()}
    if collection_name not in cols:
        raise HTTPException(status_code=404, detail="Collection not found")

    content = await file.read()
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="File too large (max 50 MB)")

    text = _extract_text(content, file.filename or "", file.content_type or "")
    chunks = _chunk_text(text, chunk_size, chunk_overlap)
    if not chunks:
        raise HTTPException(status_code=400, detail="No text content extracted from file")

    embeddings = _embed_chunks(chunks)
    from qdrant_client.models import PointStruct
    points = [
        PointStruct(
            id=str(uuid.uuid4()),
            vector=emb,
            payload={"text": chunk, "source": file.filename, "chunk_index": i},
        )
        for i, (chunk, emb) in enumerate(zip(chunks, embeddings))
    ]
    added = qs.upsert_points(collection_name, points)
    await write_audit_log(
        db, "UPLOAD_DOCUMENT_TO_RAG", "rag_document", "POST",
        f"/api/v1/admin/rag/collections/{collection_name}/upload",
        resource_id=collection_name,
        new_value={"filename": file.filename, "chunks": added},
    )
    return UploadDocumentResponse(
        collection=collection_name,
        points_added=added,
        filename=file.filename or "unknown",
        message=f"Embedded {added} chunks into collection '{collection_name}'",
    )


@router.delete("/collections/{collection_name}/points")
async def delete_points(
    collection_name: str,
    body: DeletePointsRequest,
    admin: SuperAdmin = Depends(require_super_admin),
    db: AsyncSession = Depends(get_db),
):
    cols = {c["name"] for c in qs.list_collections()}
    if collection_name not in cols:
        raise HTTPException(status_code=404, detail="Collection not found")
    deleted = qs.delete_points(collection_name, body.point_ids)
    await write_audit_log(
        db, "DELETE_QDRANT_POINTS", "rag_point", "DELETE",
        f"/api/v1/admin/rag/collections/{collection_name}/points",
        resource_id=collection_name,
        new_value={"point_ids": body.point_ids},
    )
    return {"deleted": deleted, "collection": collection_name}


@router.post("/collections/{collection_name}/search")
async def search_collection(
    collection_name: str,
    body: SearchRequest,
    admin: SuperAdmin = Depends(require_super_admin),
):
    cols = {c["name"] for c in qs.list_collections()}
    if collection_name not in cols:
        raise HTTPException(status_code=404, detail="Collection not found")
    vector = _embed_single(body.query)
    results = qs.search_points(collection_name, vector, body.limit, body.score_threshold)
    return {"results": results, "count": len(results)}


# ── Text extraction helpers ──────────────────────────────────────────────────

def _extract_text(content: bytes, filename: str, content_type: str) -> str:
    fn_lower = filename.lower()
    if fn_lower.endswith(".pdf") or "pdf" in content_type:
        try:
            import fitz
            doc = fitz.open(stream=content, filetype="pdf")
            return "\n".join(page.get_text() for page in doc)
        except Exception:
            pass
    if fn_lower.endswith(".txt") or "text" in content_type:
        return content.decode("utf-8", errors="replace")
    if fn_lower.endswith(".docx"):
        try:
            import docx, io
            doc = docx.Document(io.BytesIO(content))
            return "\n".join(p.text for p in doc.paragraphs)
        except Exception:
            pass
    return content.decode("utf-8", errors="replace")


def _chunk_text(text: str, chunk_size: int, overlap: int) -> List[str]:
    words = text.split()
    if not words:
        return []
    chunks, start = [], 0
    while start < len(words):
        end = min(start + chunk_size, len(words))
        chunks.append(" ".join(words[start:end]))
        start += chunk_size - overlap
    return [c for c in chunks if c.strip()]


_model = None


def _get_embedding_model():
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer
        from app.core.config import settings
        _model = SentenceTransformer(settings.EMBEDDING_MODEL)
    return _model


def _embed_chunks(chunks: List[str]) -> List[List[float]]:
    model = _get_embedding_model()
    return model.encode(chunks, normalize_embeddings=True).tolist()


def _embed_single(text: str) -> List[float]:
    model = _get_embedding_model()
    return model.encode([text], normalize_embeddings=True)[0].tolist()
