"""Celery tasks for document processing with full RAG pipeline."""

import asyncio
import hashlib
import io
import logging
import time
from pathlib import Path
from typing import Optional

from celery_app import celery

logger = logging.getLogger(__name__)


def _run_async(coro):
    """Run an async function from a sync Celery task.

    Disposes the inherited asyncpg connection pool before creating a fresh
    event loop so forked worker processes don't get "Future attached to a
    different loop" errors.
    """
    from app.core.database import engine
    # Drop parent-process connections; new ones will bind to the new loop.
    engine.sync_engine.dispose(close=False)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@celery.task(name="app.tasks.document_tasks.process_document_task", bind=True, max_retries=3)
def process_document_task(self, document_id: str, file_path: str, chatbot_id: str, 
                          org_id: str, metadata: dict):
    """
    Process an uploaded document through the full RAG pipeline.
    
    Pipeline: scan → parse → chunk → embed → index
    """
    from sqlalchemy import select
    from app.core.database import async_session
    from app.models.document import Document, DocumentStatus, DocumentChunk
    from app.services.embedding_service import embed_texts
    from app.core.config import settings
    
    async def _process():
        async with async_session() as db:
            # Get document record
            result = await db.execute(select(Document).where(Document.id == document_id))
            document = result.scalar_one_or_none()
            if not document:
                logger.error("Document %s not found", document_id)
                return
            
            start_time = time.time()
            chunk_count = 0
            
            try:
                # Update status to processing
                document.status = DocumentStatus.PROCESSING
                await db.commit()
                
                # Step 1: Parse document based on file type
                logger.info("Parsing document %s from %s", document_id, file_path)
                text_content = await _parse_document(file_path, document.content_type)
                
                if not text_content or len(text_content.strip()) == 0:
                    raise ValueError("No text content extracted from document")
                
                # Step 2: Semantic chunking
                logger.info("Chunking document %s", document_id)
                chunks = _chunk_document(
                    text_content, 
                    chunk_size=settings.CHUNK_SIZE,
                    overlap=settings.CHUNK_OVERLAP
                )
                
                # Step 3: Generate embeddings
                logger.info("Generating embeddings for %d chunks", len(chunks))
                embeddings = embed_texts(chunks)  # returns (N, 384) ndarray
                
                # Step 4: Store chunks in database with embeddings
                logger.info("Storing %d chunks in database", len(chunks))
                for i, (chunk_text, embedding) in enumerate(zip(chunks, embeddings)):
                    chunk = DocumentChunk(
                        document_id=document_id,
                        chatbot_id=chatbot_id,
                        chunk_index=i,
                        content=chunk_text,
                        embedding=embedding.tolist(),  # pgvector needs a plain list
                    )
                    db.add(chunk)
                    chunk_count += 1

                await db.flush()

                # Populate tsvector for BM25 sparse retrieval (critical for hybrid search)
                from sqlalchemy import text as sa_text
                await db.execute(
                    sa_text("""
                        UPDATE document_chunks
                        SET search_vector = to_tsvector('english', content)
                        WHERE document_id = :doc_id AND search_vector IS NULL
                    """),
                    {"doc_id": document_id},
                )

                # Step 5: Index in Qdrant for vector search
                logger.info("Indexing chunks in Qdrant collection state_%s", org_id)
                await _index_in_qdrant(
                    org_id=org_id,
                    chatbot_id=chatbot_id,
                    document_id=document_id,
                    chunks=chunks,
                    embeddings=embeddings
                )
                
                # Update document status
                processing_time = int((time.time() - start_time) * 1000)
                document.status = DocumentStatus.READY
                document.chunk_count = chunk_count
                document.processing_time_ms = processing_time
                await db.commit()

                logger.info(
                    "Document %s processed successfully: %d chunks in %dms",
                    document_id, chunk_count, processing_time
                )

                # Clean up temp file only after full success (keep it for retries)
                try:
                    Path(file_path).unlink(missing_ok=True)
                except Exception as e:
                    logger.warning("Failed to clean up temp file %s: %s", file_path, e)

            except Exception as e:
                logger.exception("Document processing failed for %s", document_id)
                document.status = DocumentStatus.FAILED
                document.error_message = str(e)[:500]
                await db.commit()
                raise
    
    try:
        _run_async(_process())
    except Exception as exc:
        logger.error("Document processing failed for %s: %s", document_id, exc)
        raise self.retry(exc=exc, countdown=60)


async def _parse_document(file_path: str, content_type: str) -> str:
    """Parse document and extract text content."""
    path = Path(file_path)
    
    if not path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")
    
    suffix = path.suffix.lower()
    
    try:
        if suffix == '.pdf' or 'pdf' in content_type:
            return await _parse_pdf(file_path)
        elif suffix in ['.docx', '.doc'] or 'word' in content_type:
            return await _parse_docx(file_path)
        elif suffix in ['.txt', '.md', '.rst'] or 'text' in content_type:
            return await _parse_text(file_path)
        elif suffix in ['.html', '.htm'] or 'html' in content_type:
            return await _parse_html(file_path)
        else:
            # Try text extraction as fallback
            return await _parse_text(file_path)
    except Exception as e:
        logger.error("Failed to parse %s: %s", file_path, e)
        raise ValueError(f"Unsupported or corrupted file format: {e}")


async def _parse_pdf(file_path: str) -> str:
    """Parse PDF using PyMuPDF."""
    import fitz  # PyMuPDF
    
    text_parts = []
    with fitz.open(file_path) as doc:
        for page in doc:
            text_parts.append(page.get_text())
    
    return "\n\n".join(text_parts)


async def _parse_docx(file_path: str) -> str:
    """Parse DOCX using python-docx."""
    from docx import Document
    
    doc = Document(file_path)
    text_parts = []
    
    for para in doc.paragraphs:
        if para.text.strip():
            text_parts.append(para.text)
    
    # Also extract text from tables
    for table in doc.tables:
        for row in table.rows:
            row_text = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if row_text:
                text_parts.append(" | ".join(row_text))
    
    return "\n\n".join(text_parts)


async def _parse_text(file_path: str) -> str:
    """Parse plain text file."""
    encodings = ['utf-8', 'latin-1', 'cp1252', 'iso-8859-1']
    
    for encoding in encodings:
        try:
            with open(file_path, 'r', encoding=encoding) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    
    raise ValueError("Could not decode text file with any supported encoding")


async def _parse_html(file_path: str) -> str:
    """Parse HTML and extract text."""
    from bs4 import BeautifulSoup
    
    with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
        soup = BeautifulSoup(f.read(), 'html.parser')
    
    # Remove script and style elements
    for script in soup(["script", "style"]):
        script.decompose()
    
    return soup.get_text(separator='\n', strip=True)


def _chunk_document(text: str, chunk_size: int = 500, overlap: int = 50) -> list:
    """
    Split document into semantic chunks.
    
    Uses recursive character splitting with paragraph boundary awareness.
    """
    if not text or len(text.strip()) == 0:
        return []
    
    # Clean text
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    
    # Split by paragraphs first
    paragraphs = [p.strip() for p in text.split('\n\n') if p.strip()]
    
    chunks = []
    current_chunk = []
    current_length = 0
    
    for paragraph in paragraphs:
        paragraph_length = len(paragraph)
        
        # If single paragraph exceeds chunk size, split it
        if paragraph_length > chunk_size:
            # Flush current chunk if any
            if current_chunk:
                chunks.append(' '.join(current_chunk))
                # Keep overlap for context
                overlap_text = ' '.join(current_chunk)[-overlap:] if overlap > 0 else ''
                current_chunk = [overlap_text] if overlap_text else []
                current_length = len(overlap_text)
            
            # Split long paragraph by sentences
            sentences = paragraph.replace('. ', '.|').replace('! ', '!|').replace('? ', '?|').split('|')
            for sentence in sentences:
                if current_length + len(sentence) > chunk_size and current_chunk:
                    chunks.append(' '.join(current_chunk))
                    overlap_text = ' '.join(current_chunk)[-overlap:] if overlap > 0 else ''
                    current_chunk = [overlap_text] if overlap_text else []
                    current_length = len(overlap_text)
                
                current_chunk.append(sentence)
                current_length += len(sentence)
        else:
            # Check if adding this paragraph exceeds chunk size
            if current_length + paragraph_length > chunk_size and current_chunk:
                chunks.append('\n\n'.join(current_chunk))
                # Keep last part for overlap
                if overlap > 0 and current_chunk:
                    last_chunk_text = '\n\n'.join(current_chunk)
                    overlap_text = last_chunk_text[-overlap:]
                    current_chunk = [overlap_text]
                    current_length = len(overlap_text)
                else:
                    current_chunk = []
                    current_length = 0
            
            current_chunk.append(paragraph)
            current_length += paragraph_length
    
    # Don't forget the last chunk
    if current_chunk:
        chunks.append('\n\n'.join(current_chunk))
    
    return chunks


async def _index_in_qdrant(org_id: str, chatbot_id: str, document_id: str,
                           chunks: list, embeddings: list):
    """Index document chunks in Qdrant vector database."""
    from qdrant_client import QdrantClient
    from qdrant_client.models import PointStruct
    from app.core.config import settings
    
    client = QdrantClient(host=settings.QDRANT_HOST, port=settings.QDRANT_PORT)
    collection_name = f"state_{org_id}"
    
    # Ensure collection exists
    try:
        client.get_collection(collection_name)
    except Exception:
        # Create collection if not exists
        from qdrant_client.models import Distance, VectorParams
        client.create_collection(
            collection_name=collection_name,
            vectors_config=VectorParams(
                size=settings.EMBEDDING_DIMENSION,
                distance=Distance.COSINE
            )
        )
    
    # Prepare points
    points = []
    for i, (chunk_text, embedding) in enumerate(zip(chunks, embeddings)):
        point_id = hashlib.md5(f"{document_id}:{i}".encode()).hexdigest()
        points.append(PointStruct(
            id=point_id,
            vector=embedding.tolist() if hasattr(embedding, 'tolist') else embedding,
            payload={
                "text": chunk_text,
                "chatbot_id": chatbot_id,
                "document_id": document_id,
                "chunk_index": i,
            }
        ))
    
    # Upsert in batches
    batch_size = 100
    for i in range(0, len(points), batch_size):
        batch = points[i:i + batch_size]
        client.upsert(collection_name=collection_name, points=batch)


@celery.task(name="app.tasks.document_tasks.reprocess_document_task", bind=True, max_retries=2)
def reprocess_document_task(self, document_id: str, file_path: str, chatbot_id: str, org_id: str):
    """Reprocess an existing document."""
    # Reuse the main processing logic
    return process_document_task(document_id, file_path, chatbot_id, org_id, {})


@celery.task(name="app.tasks.document_tasks.delete_document_task", bind=True)
def delete_document_task(self, document_id: str, org_id: str):
    """Delete document and its embeddings from all storage."""
    from sqlalchemy import select, delete
    from app.core.database import async_session
    from app.models.document import Document, DocumentChunk
    from qdrant_client import QdrantClient
    from app.core.config import settings
    
    async def _delete():
        async with async_session() as db:
            # Get chatbot_id for the document
            result = await db.execute(
                select(DocumentChunk.chatbot_id)
                .where(DocumentChunk.document_id == document_id)
                .limit(1)
            )
            row = result.first()
            chatbot_id = row[0] if row else None
            
            # Delete from Qdrant
            try:
                client = QdrantClient(host=settings.QDRANT_HOST, port=settings.QDRANT_PORT)
                collection_name = f"state_{org_id}"
                
                # Delete points with matching document_id
                client.delete(
                    collection_name=collection_name,
                    points_selector={
                        "filter": {
                            "must": [
                                {"key": "document_id", "match": {"value": str(document_id)}}
                            ]
                        }
                    }
                )
            except Exception as e:
                logger.error("Failed to delete from Qdrant: %s", e)
            
            # Delete chunks from database
            await db.execute(
                delete(DocumentChunk).where(DocumentChunk.document_id == document_id)
            )
            
            # Delete document record
            await db.execute(
                delete(Document).where(Document.id == document_id)
            )
            
            await db.commit()
            logger.info("Document %s deleted successfully", document_id)
    
    _run_async(_delete())


@celery.task(name="app.tasks.document_tasks.batch_process_task")
def batch_process_task(document_ids: list, org_id: str):
    """Process multiple documents in batch."""
    results = []
    for doc_info in document_ids:
        try:
            result = process_document_task.delay(
                document_id=doc_info['document_id'],
                file_path=doc_info['file_path'],
                chatbot_id=doc_info['chatbot_id'],
                org_id=org_id,
                metadata=doc_info.get('metadata', {})
            )
            results.append({"document_id": doc_info['document_id'], "job_id": result.id})
        except Exception as e:
            results.append({"document_id": doc_info['document_id'], "error": str(e)})
    
    return results
