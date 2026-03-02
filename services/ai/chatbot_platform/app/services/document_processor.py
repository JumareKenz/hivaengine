"""
Document processor: parse → chunk → embed → store in pgvector.
Handles PDF, DOCX, TXT, CSV, and HTML files.
"""

import hashlib
import io
import logging
import re
import time
from typing import List, Tuple

from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import async_session
from app.models.document import Document, DocumentChunk, DocumentStatus
from app.services.embedding_service import embed_texts

logger = logging.getLogger(__name__)

SUPPORTED_TYPES = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "text/plain": "txt",
    "text/csv": "csv",
    "text/html": "html",
}


def compute_file_hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def extract_text_from_pdf(content: bytes) -> Tuple[str, int]:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(content))
    pages = []
    for page in reader.pages:
        text = page.extract_text() or ""
        pages.append(text)
    return "\n\n".join(pages), len(reader.pages)


def extract_text_from_docx(content: bytes) -> Tuple[str, int]:
    from docx import Document as DocxDocument
    doc = DocxDocument(io.BytesIO(content))
    paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
    return "\n\n".join(paragraphs), len(paragraphs) // 10 or 1


def extract_text_from_txt(content: bytes) -> Tuple[str, int]:
    import chardet
    detected = chardet.detect(content)
    encoding = detected.get("encoding", "utf-8") or "utf-8"
    text = content.decode(encoding, errors="replace")
    return text, 1


def extract_text_from_html(content: bytes) -> Tuple[str, int]:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(content, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header"]):
        tag.decompose()
    return soup.get_text(separator="\n", strip=True), 1


def extract_text(content: bytes, content_type: str) -> Tuple[str, int]:
    fmt = SUPPORTED_TYPES.get(content_type)
    if fmt == "pdf":
        return extract_text_from_pdf(content)
    elif fmt == "docx":
        return extract_text_from_docx(content)
    elif fmt in ("txt", "csv"):
        return extract_text_from_txt(content)
    elif fmt == "html":
        return extract_text_from_html(content)
    else:
        raise ValueError(f"Unsupported content type: {content_type}")


def chunk_text(
    full_text: str,
    chunk_size: int = settings.CHUNK_SIZE,
    chunk_overlap: int = settings.CHUNK_OVERLAP,
) -> List[dict]:
    """Split text into overlapping chunks, preserving section headings."""
    chunks = []
    current_heading = None

    # Split on double newlines to preserve paragraph structure
    paragraphs = re.split(r"\n{2,}", full_text)
    current_chunk = ""
    current_idx = 0

    for para in paragraphs:
        para = para.strip()
        if not para:
            continue

        # Detect headings (lines that are short, possibly uppercase or end with colon)
        if len(para) < 100 and (para.isupper() or para.endswith(":") or re.match(r"^#{1,3}\s", para)):
            current_heading = para.lstrip("#").strip().rstrip(":")

        if len(current_chunk) + len(para) + 2 > chunk_size and current_chunk:
            chunks.append({
                "content": current_chunk.strip(),
                "section_heading": current_heading,
                "chunk_index": current_idx,
            })
            current_idx += 1
            # Keep overlap from end of previous chunk
            overlap_text = current_chunk[-chunk_overlap:] if chunk_overlap else ""
            current_chunk = overlap_text + "\n\n" + para
        else:
            current_chunk = (current_chunk + "\n\n" + para) if current_chunk else para

    if current_chunk.strip():
        chunks.append({
            "content": current_chunk.strip(),
            "section_heading": current_heading,
            "chunk_index": current_idx,
        })

    return chunks


async def process_document(document_id: str, file_content: bytes) -> None:
    """
    Full document processing pipeline (called from Celery task).
    Parse → chunk → embed → store in pgvector with tsvector.
    """
    start_time = time.time()

    async with async_session() as db:
        try:
            # Mark as processing
            await db.execute(
                update(Document)
                .where(Document.id == document_id)
                .values(status=DocumentStatus.PROCESSING)
            )
            await db.commit()

            # Load document record
            from sqlalchemy import select
            result = await db.execute(select(Document).where(Document.id == document_id))
            doc = result.scalar_one()

            # Extract text
            full_text, page_count = extract_text(file_content, doc.content_type)
            if not full_text.strip():
                raise ValueError("No text content extracted from document")

            # Chunk
            chunks = chunk_text(full_text)
            if not chunks:
                raise ValueError("No chunks generated from document text")

            # Embed all chunks
            chunk_texts = [c["content"] for c in chunks]
            embeddings = embed_texts(chunk_texts)

            # Store chunks with embeddings and tsvector
            for chunk_data, embedding in zip(chunks, embeddings):
                db_chunk = DocumentChunk(
                    document_id=doc.id,
                    chatbot_id=doc.chatbot_id,
                    chunk_index=chunk_data["chunk_index"],
                    content=chunk_data["content"],
                    embedding=embedding.tolist(),
                    section_heading=chunk_data.get("section_heading"),
                )
                db.add(db_chunk)

            await db.flush()

            # Update tsvector column using SQL
            await db.execute(
                text("""
                    UPDATE document_chunks
                    SET search_vector = to_tsvector('english', content)
                    WHERE document_id = :doc_id AND search_vector IS NULL
                """),
                {"doc_id": str(document_id)},
            )

            # Update document status
            processing_time_ms = int((time.time() - start_time) * 1000)
            await db.execute(
                update(Document)
                .where(Document.id == document_id)
                .values(
                    status=DocumentStatus.READY,
                    chunk_count=len(chunks),
                    page_count=page_count,
                    processing_time_ms=processing_time_ms,
                )
            )
            await db.commit()
            logger.info(
                "Document %s processed: %d chunks in %dms",
                document_id, len(chunks), processing_time_ms,
            )

        except Exception as e:
            logger.error("Document processing failed for %s: %s", document_id, e)
            await db.rollback()
            async with async_session() as db2:
                await db2.execute(
                    update(Document)
                    .where(Document.id == document_id)
                    .values(status=DocumentStatus.FAILED, error_message=str(e)[:1000])
                )
                await db2.commit()
            raise
