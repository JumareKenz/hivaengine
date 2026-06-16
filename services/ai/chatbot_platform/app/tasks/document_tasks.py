"""
Celery tasks for document processing — full RAG pipeline.

Fixes applied:
  F1d : SHA-256 point IDs in Qdrant (not MD5)
  F9  : INDEXING_PARTIAL status when Qdrant write fails
  F10 : DOCX table extraction
  F13 : Batch sentence embedding in semantic chunker
  P4-4: Dual-write path — every document written to BOTH pgvector AND Qdrant
  P4-5: XLSX / PPTX extraction
  P3-4: Celery max_retries=3 with exponential backoff on Qdrant write failures
"""

import asyncio
import hashlib
import logging
import time
from pathlib import Path

from celery_app import celery

logger = logging.getLogger(__name__)


def _run_async(coro):
    """Run an async coroutine from a synchronous Celery task.

    Disposes the inherited asyncpg pool before creating a new event loop
    so forked workers don't get 'Future attached to a different loop' errors.
    """
    from app.core.database import engine
    engine.sync_engine.dispose(close=False)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ---------------------------------------------------------------------------
# Main processing task
# ---------------------------------------------------------------------------

@celery.task(
    name="app.tasks.document_tasks.process_document_task",
    bind=True,
    max_retries=3,
    default_retry_delay=60,
)
def process_document_task(self, document_id: str, file_path: str, chatbot_id: str,
                          org_id: str, metadata: dict):
    """
    Process an uploaded document through the full RAG pipeline.

    Pipeline:  scan → parse → front-matter strip → FAQ extract → chunk
               → embed → pgvector (dual-write) → Qdrant (dual-write) → status
    """
    from sqlalchemy import select
    from sqlalchemy import text as sa_text
    from app.core.database import async_session
    from app.models.document import Document, DocumentStatus, DocumentChunk
    from app.services.document_processor import (
        extract_text, strip_front_matter, extract_faq_content, chunk_text,
    )
    from app.services.embedding_service import embed_texts
    from app.core.config import settings

    async def _process():
        async with async_session() as db:
            result = await db.execute(select(Document).where(Document.id == document_id))
            document = result.scalar_one_or_none()
            if not document:
                logger.error("document_not_found id=%s", document_id)
                return

            start_time = time.time()

            try:
                document.status = DocumentStatus.PROCESSING
                await db.commit()

                # Step 1 — Parse
                file_bytes = Path(file_path).read_bytes()
                full_text, page_count = extract_text(file_bytes, document.content_type)
                if not full_text.strip():
                    raise ValueError("No text content extracted from document")

                # Step 2 — Front-matter strip
                full_text = strip_front_matter(full_text, filename=document.filename)
                if not full_text.strip():
                    raise ValueError("No text remained after front-matter filtering")

                # Step 3 — FAQ extraction
                faq_chunks, faq_meta = extract_faq_content(full_text)
                if faq_meta["is_faq"] and faq_meta["pairs_found"] > 0:
                    import re
                    remaining = full_text
                    for pair in faq_chunks:
                        if "faq_data" in pair:
                            q = re.escape(pair["faq_data"]["question"].strip())
                            a = re.escape(pair["faq_data"]["answer"].strip()[:200])
                            remaining = re.sub(q, "", remaining, count=1)
                            remaining = re.sub(a, "", remaining, count=1)
                    regular = chunk_text(remaining) if remaining.strip() else []
                    chunks = faq_chunks + regular
                    for i, c in enumerate(chunks):
                        c["chunk_index"] = i
                else:
                    chunks = chunk_text(full_text)

                if not chunks:
                    raise ValueError("No chunks generated")

                # Step 4 — Embed (batch, single call)
                chunk_texts_list = [c["content"] for c in chunks]
                embeddings = embed_texts(chunk_texts_list)

                # Step 5 — pgvector dual-write (P4-4)
                for chunk_data, embedding in zip(chunks, embeddings):
                    db_chunk = DocumentChunk(
                        document_id=document_id,
                        chatbot_id=chatbot_id,
                        chunk_index=chunk_data["chunk_index"],
                        content=chunk_data["content"],
                        embedding=embedding.tolist(),
                        section_heading=chunk_data.get("section_heading"),
                    )
                    db.add(db_chunk)

                await db.flush()

                # Populate tsvector for BM25
                await db.execute(
                    sa_text("""
                        UPDATE document_chunks
                        SET search_vector = to_tsvector('english', content)
                        WHERE document_id = :doc_id AND search_vector IS NULL
                    """),
                    {"doc_id": document_id},
                )

                # Step 6 — Qdrant dual-write (P4-4) with INDEXING_PARTIAL on failure (F9)
                qdrant_ok = False
                try:
                    await _index_in_qdrant(
                        org_id=org_id,
                        chatbot_id=chatbot_id,
                        document_id=document_id,
                        chunks=chunks,
                        embeddings=embeddings,
                    )
                    qdrant_ok = True
                except Exception as qdrant_err:
                    logger.error(
                        "qdrant_write_failed doc=%s org=%s error=%s",
                        document_id, org_id, qdrant_err,
                    )

                processing_ms = int((time.time() - start_time) * 1000)
                final_status = (
                    DocumentStatus.READY if qdrant_ok else DocumentStatus.INDEXING_PARTIAL
                )
                document.status = final_status
                document.chunk_count = len(chunks)
                document.page_count = page_count
                document.processing_time_ms = processing_ms
                await db.commit()

                logger.info(
                    "document_processed id=%s chunks=%d ms=%d status=%s faq=%s",
                    document_id, len(chunks), processing_ms, final_status.value,
                    faq_meta.get("is_faq"),
                )

                # Clean up temp file after full success
                try:
                    Path(file_path).unlink(missing_ok=True)
                except Exception as exc:
                    logger.warning("temp_file_cleanup_failed path=%s error=%s", file_path, exc)

            except Exception as exc:
                logger.exception("document_processing_failed id=%s", document_id)
                document.status = DocumentStatus.FAILED
                document.error_message = str(exc)[:500]
                await db.commit()
                raise

    try:
        _run_async(_process())
    except Exception as exc:
        logger.error("document_task_failed id=%s attempt=%d error=%s",
                     document_id, self.request.retries, exc)
        # Exponential backoff: 60s, 120s, 240s
        raise self.retry(exc=exc, countdown=60 * (2 ** self.request.retries))


# ---------------------------------------------------------------------------
# Qdrant indexer (P4-4 dual-write, F1d SHA-256 IDs)
# ---------------------------------------------------------------------------

async def _index_in_qdrant(org_id: str, chatbot_id: str, document_id: str,
                           chunks: list, embeddings) -> None:
    """Write chunks to Qdrant. Raises on failure so caller can set INDEXING_PARTIAL."""
    from qdrant_client.models import Distance, PointStruct, VectorParams
    from app.core.config import settings
    from app.services.rag_engine import _get_qdrant_client

    client = _get_qdrant_client()
    if client is None:
        raise RuntimeError("QdrantClient unavailable")

    collection_name = f"state_{org_id}"

    # Ensure collection exists with correct dimension
    try:
        info = client.get_collection(collection_name)
        stored_dim = info.config.params.vectors.size  # type: ignore[union-attr]
        if stored_dim != settings.EMBEDDING_DIMENSION:
            logger.warning(
                "qdrant_recreating_collection name=%s old_dim=%d new_dim=%d",
                collection_name, stored_dim, settings.EMBEDDING_DIMENSION,
            )
            client.delete_collection(collection_name)
            raise Exception("recreate")
    except Exception:
        client.create_collection(
            collection_name=collection_name,
            vectors_config=VectorParams(
                size=settings.EMBEDDING_DIMENSION,
                distance=Distance.COSINE,
            ),
        )

    # Build points using stable SHA-256 UUIDs (F1d)
    points = []
    for chunk_data, embedding in zip(chunks, embeddings):
        raw = hashlib.sha256(
            f"{document_id}:{chunk_data['chunk_index']}".encode()
        ).hexdigest()[:32]
        point_id = f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"
        points.append(PointStruct(
            id=point_id,
            vector=embedding.tolist() if hasattr(embedding, "tolist") else list(embedding),
            payload={
                "text": chunk_data["content"],
                "chatbot_id": chatbot_id,
                "document_id": document_id,
                "chunk_index": chunk_data["chunk_index"],
            },
        ))

    batch_size = 100
    for i in range(0, len(points), batch_size):
        client.upsert(collection_name=collection_name, points=points[i:i + batch_size])

    logger.info(
        "qdrant_indexed collection=%s chunks=%d", collection_name, len(points)
    )


# ---------------------------------------------------------------------------
# Retry task for INDEXING_PARTIAL documents (P3-4)
# ---------------------------------------------------------------------------

@celery.task(
    name="app.tasks.document_tasks.retry_qdrant_index_task",
    bind=True,
    max_retries=3,
    default_retry_delay=120,
)
def retry_qdrant_index_task(self, document_id: str, org_id: str):
    """
    Re-attempt Qdrant indexing for documents stuck in INDEXING_PARTIAL.
    Called by the Celery beat schedule (every 30 min) or manually.
    """
    from sqlalchemy import select, update
    from app.core.database import async_session
    from app.models.document import Document, DocumentStatus, DocumentChunk

    async def _retry():
        async with async_session() as db:
            doc_result = await db.execute(select(Document).where(Document.id == document_id))
            doc = doc_result.scalar_one_or_none()
            if not doc or doc.status != DocumentStatus.INDEXING_PARTIAL:
                return

            chunk_result = await db.execute(
                select(DocumentChunk).where(DocumentChunk.document_id == document_id)
            )
            chunks_rows = chunk_result.scalars().all()
            if not chunks_rows:
                logger.warning(
                    "qdrant_retry_no_chunks doc=%s — cannot re-index", document_id
                )
                return

            chunks = [{"content": c.content, "chunk_index": c.chunk_index} for c in chunks_rows]
            embeddings = [c.embedding for c in chunks_rows]

            try:
                from app.models.chatbot import Chatbot
                chatbot_result = await db.execute(
                    select(Chatbot.organization_id).where(
                        Chatbot.id == doc.chatbot_id
                    )
                )
                org_id_resolved = str(chatbot_result.scalar_one())

                await _index_in_qdrant(
                    org_id=org_id_resolved,
                    chatbot_id=str(doc.chatbot_id),
                    document_id=document_id,
                    chunks=chunks,
                    embeddings=embeddings,
                )
                await db.execute(
                    update(Document)
                    .where(Document.id == document_id)
                    .values(status=DocumentStatus.READY)
                )
                await db.commit()
                logger.info("qdrant_retry_success doc=%s", document_id)
            except Exception as exc:
                logger.error("qdrant_retry_failed doc=%s error=%s", document_id, exc)
                raise

    try:
        _run_async(_retry())
    except Exception as exc:
        raise self.retry(exc=exc, countdown=120 * (2 ** self.request.retries))


# ---------------------------------------------------------------------------
# Beat task: scan for INDEXING_PARTIAL docs and re-queue them (P3-4)
# ---------------------------------------------------------------------------

@celery.task(name="app.tasks.document_tasks.scan_and_retry_partial_task")
def scan_and_retry_partial_task():
    """Run every 30 min; dispatches retry_qdrant_index_task for each stuck doc."""
    from sqlalchemy import select
    from app.core.database import async_session
    from app.models.document import Document, DocumentStatus
    from app.models.chatbot import Chatbot

    async def _scan():
        async with async_session() as db:
            rows = await db.execute(
                select(Document.id, Chatbot.organization_id)
                .join(Chatbot, Chatbot.id == Document.chatbot_id)
                .where(Document.status == DocumentStatus.INDEXING_PARTIAL)
                .limit(50)
            )
            docs = rows.fetchall()
            for doc_id, org_id in docs:
                retry_qdrant_index_task.delay(str(doc_id), str(org_id))
                logger.info("qdrant_retry_queued doc=%s", doc_id)
            if docs:
                logger.info("scan_partial_docs found=%d", len(docs))

    _run_async(_scan())


# ---------------------------------------------------------------------------
# Reprocess / delete helpers (unchanged logic, updated to use _index_in_qdrant)
# ---------------------------------------------------------------------------

@celery.task(name="app.tasks.document_tasks.reprocess_document_task", bind=True, max_retries=2)
def reprocess_document_task(self, document_id: str, file_path: str, chatbot_id: str, org_id: str):
    return _run_async(_reprocess(document_id, file_path, chatbot_id, org_id))


async def _reprocess(document_id, file_path, chatbot_id, org_id):
    process_document_task.apply(args=[document_id, file_path, chatbot_id, org_id, {}])


@celery.task(name="app.tasks.document_tasks.delete_document_task", bind=True)
def delete_document_task(self, document_id: str, org_id: str):
    from sqlalchemy import delete, select
    from app.core.database import async_session
    from app.models.document import Document, DocumentChunk
    from app.services.rag_engine import _get_qdrant_client
    from qdrant_client.models import FilterSelector, Filter, FieldCondition, MatchValue

    async def _delete():
        async with async_session() as db:
            client = _get_qdrant_client()
            if client:
                try:
                    collection_name = f"state_{org_id}"
                    client.delete(
                        collection_name=collection_name,
                        points_selector=FilterSelector(
                            filter=Filter(
                                must=[FieldCondition(
                                    key="document_id",
                                    match=MatchValue(value=str(document_id)),
                                )]
                            )
                        ),
                    )
                except Exception as exc:
                    logger.error("qdrant_delete_failed doc=%s error=%s", document_id, exc)

            await db.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
            await db.execute(delete(Document).where(Document.id == document_id))
            await db.commit()
            logger.info("document_deleted id=%s", document_id)

    _run_async(_delete())


@celery.task(name="app.tasks.document_tasks.batch_process_task")
def batch_process_task(document_ids: list, org_id: str):
    results = []
    for doc_info in document_ids:
        try:
            result = process_document_task.delay(
                document_id=doc_info["document_id"],
                file_path=doc_info["file_path"],
                chatbot_id=doc_info["chatbot_id"],
                org_id=org_id,
                metadata=doc_info.get("metadata", {}),
            )
            results.append({"document_id": doc_info["document_id"], "job_id": result.id})
        except Exception as exc:
            results.append({"document_id": doc_info["document_id"], "error": str(exc)})
    return results
