"""
Document processor: parse → chunk → embed → store in pgvector + Qdrant.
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

# ---------------------------------------------------------------------------
# Startup check: warn if pytesseract is not installed (Fix 2)
# ---------------------------------------------------------------------------
try:
    import pytesseract as _pytesseract  # noqa: F401
    _OCR_AVAILABLE = True
except ImportError:
    _OCR_AVAILABLE = False
    logger.warning(
        "OCR unavailable: pytesseract not installed. "
        "Image-based PDF pages will be skipped. "
        "Install pytesseract and tesseract-ocr for full coverage."
    )

SUPPORTED_TYPES = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "text/plain": "txt",
    "text/csv": "csv",
    "text/html": "html",
}


def compute_file_hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# ---------------------------------------------------------------------------
# Fix 1 + Fix 2 — PDF extraction via fitz with OCR fallback
# ---------------------------------------------------------------------------

def extract_text_from_pdf(content: bytes) -> Tuple[str, int]:
    """
    Extract text from PDF using PyMuPDF (fitz).

    For pages where extracted text is <50 characters (likely image-only),
    attempts OCR via pytesseract if available. Pages that yield nothing
    from either method are silently skipped — the pipeline continues.

    Returns (full_text, page_count).
    """
    import fitz  # PyMuPDF

    doc = fitz.open(stream=content, filetype="pdf")
    pages = []

    for i, page in enumerate(doc):
        page_text = page.get_text("text")

        if len(page_text.strip()) < 50:
            logger.warning(
                "Page %d: <50 chars extracted — likely image-only page. %s",
                i + 1,
                "Attempting OCR." if _OCR_AVAILABLE else "OCR not available.",
            )

            if _OCR_AVAILABLE:
                try:
                    import pytesseract
                    from PIL import Image

                    pix = page.get_pixmap(dpi=200)
                    img = Image.open(io.BytesIO(pix.tobytes("png")))
                    ocr_text = pytesseract.image_to_string(img, lang="eng")

                    if len(ocr_text.strip()) > 50:
                        logger.info(
                            "Page %d: OCR extracted %d chars", i + 1, len(ocr_text)
                        )
                        page_text = ocr_text
                    else:
                        logger.warning(
                            "Page %d: OCR also returned <50 chars — "
                            "image quality too low or non-text page",
                            i + 1,
                        )
                        page_text = ""
                except Exception as exc:
                    logger.warning("Page %d: OCR failed: %s", i + 1, exc)
                    page_text = ""
            else:
                page_text = ""

        pages.append(page_text)

    page_count = len(doc)
    doc.close()
    return "\n\n".join(p for p in pages if p.strip()), page_count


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


# ---------------------------------------------------------------------------
# Fix 3B — Front-matter stripping
# ---------------------------------------------------------------------------

_TOC_LINE = re.compile(r'.+\.{2,}\d+\s*$')
_DOT_DIGIT_LINE = re.compile(r'^[\.\s\d]+$')
_SHORT_DIGIT_LINE = re.compile(r'^.{1,60}\d\s*$')
_SINGLE_ALPHA = re.compile(r'^\s*[a-zA-Z]\s*$')
_META_KEYWORDS = re.compile(
    r'all rights reserved|isbn|\xa9|copyright|published by|'
    r'printed in|first published|revised',
    re.IGNORECASE,
)
_ADDRESS_KEYWORDS = re.compile(
    r'tel:|fax:|email:|website:|p\.o\.\s*box|p\.m\.b',
    re.IGNORECASE,
)


def _is_front_matter_line(line: str) -> bool:
    return bool(
        _TOC_LINE.match(line)
        or _DOT_DIGIT_LINE.match(line)
        or _SHORT_DIGIT_LINE.match(line)
        or _SINGLE_ALPHA.match(line)
        or _META_KEYWORDS.search(line)
        or _ADDRESS_KEYWORDS.search(line)
    )


def strip_front_matter(text: str, filename: str = "") -> str:
    """
    Remove front-matter paragraphs (TOC entries, copyright notices, address
    blocks, single-character pypdf artifacts) from the beginning of extracted
    document text.

    Rules:
    - A paragraph is removed only if >60% of its non-blank lines match
      at least one front-matter pattern.
    - Paragraphs longer than 800 characters are never removed.
    - Filtering stops after the first 25% of total paragraphs.
    - Logs WARNING if >20% of total text length was removed.
    """
    paragraphs = re.split(r"\n{2,}", text)
    total = len(paragraphs)
    cutoff = max(1, total // 4)  # only inspect first 25%

    original_len = len(text)
    kept: List[str] = []
    removed = 0

    for idx, para in enumerate(paragraphs):
        if idx >= cutoff:
            kept.append(para)
            continue

        # Never remove long paragraphs — they contain real content
        if len(para) > 800:
            kept.append(para)
            continue

        lines = [ln for ln in para.splitlines() if ln.strip()]
        if not lines:
            continue  # drop empty paragraphs regardless

        flagged = sum(1 for ln in lines if _is_front_matter_line(ln))
        if (flagged / len(lines)) > 0.60:
            removed += 1
        else:
            kept.append(para)

    result = "\n\n".join(kept)

    if removed:
        logger.info(
            "Front-matter filter removed %d/%d paragraphs from %s",
            removed, total, filename or "document",
        )

    if original_len:
        removed_pct = (original_len - len(result)) / original_len
        if removed_pct > 0.20:
            logger.warning(
                "Front-matter filter removed >20%% of content — review %s",
                filename or "document",
            )

    return result


# ---------------------------------------------------------------------------
# Chunker (Fix 3A values come from settings.CHUNK_SIZE / CHUNK_OVERLAP)
# ---------------------------------------------------------------------------

def chunk_text(
    full_text: str,
    chunk_size: int = settings.CHUNK_SIZE,
    chunk_overlap: int = settings.CHUNK_OVERLAP,
) -> List[dict]:
    """Split text into overlapping chunks, preserving section headings."""
    chunks = []
    current_heading = None

    paragraphs = re.split(r"\n{2,}", full_text)
    current_chunk = ""
    current_idx = 0

    for para in paragraphs:
        para = para.strip()
        if not para:
            continue

        if len(para) < 100 and (
            para.isupper()
            or para.endswith(":")
            or re.match(r"^#{1,3}\s", para)
        ):
            current_heading = para.lstrip("#").strip().rstrip(":")

        if len(current_chunk) + len(para) + 2 > chunk_size and current_chunk:
            chunks.append({
                "content": current_chunk.strip(),
                "section_heading": current_heading,
                "chunk_index": current_idx,
            })
            current_idx += 1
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


# ---------------------------------------------------------------------------
# Fix 4 — Qdrant writer (mirrors document_tasks._index_in_qdrant exactly)
# ---------------------------------------------------------------------------

async def _write_to_qdrant(
    org_id: str,
    chatbot_id: str,
    document_id: str,
    chunks: List[dict],
    embeddings: list,
) -> None:
    """
    Upsert document chunks into the per-org Qdrant collection.
    Collection is created if it does not yet exist.
    Raises on error — caller wraps in try/except.
    """
    from qdrant_client import QdrantClient
    from qdrant_client.models import Distance, PointStruct, VectorParams

    client = QdrantClient(host=settings.QDRANT_HOST, port=settings.QDRANT_PORT)
    collection_name = f"state_{org_id}"

    try:
        client.get_collection(collection_name)
    except Exception:
        client.create_collection(
            collection_name=collection_name,
            vectors_config=VectorParams(
                size=settings.EMBEDDING_DIMENSION,
                distance=Distance.COSINE,
            ),
        )

    points = []
    for chunk_data, embedding in zip(chunks, embeddings):
        point_id = hashlib.md5(
            f"{document_id}:{chunk_data['chunk_index']}".encode()
        ).hexdigest()
        points.append(
            PointStruct(
                id=point_id,
                vector=embedding.tolist() if hasattr(embedding, "tolist") else embedding,
                payload={
                    "text": chunk_data["content"],
                    "chatbot_id": chatbot_id,
                    "document_id": document_id,
                    "chunk_index": chunk_data["chunk_index"],
                },
            )
        )

    batch_size = 100
    for i in range(0, len(points), batch_size):
        client.upsert(
            collection_name=collection_name,
            points=points[i : i + batch_size],
        )

    logger.info(
        "Wrote %d chunks to Qdrant collection %s", len(points), collection_name
    )


# ---------------------------------------------------------------------------
# Main ingestion entry-point
# ---------------------------------------------------------------------------

async def process_document(document_id: str, file_content: bytes) -> None:
    """
    Full document processing pipeline (called from API and Celery).
    Parse → strip front-matter → chunk → embed → pgvector → Qdrant.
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
            result = await db.execute(
                select(Document).where(Document.id == document_id)
            )
            doc = result.scalar_one()

            # Resolve org_id for Qdrant collection (Fix 4)
            from app.models.chatbot import Chatbot
            chatbot_row = await db.execute(
                select(Chatbot.organization_id).where(Chatbot.id == doc.chatbot_id)
            )
            org_id = str(chatbot_row.scalar_one())

            # Extract text
            full_text, page_count = extract_text(file_content, doc.content_type)
            if not full_text.strip():
                raise ValueError("No text content extracted from document")

            # Strip front-matter before chunking (Fix 3B)
            full_text = strip_front_matter(full_text, filename=doc.filename)
            if not full_text.strip():
                raise ValueError(
                    "No text content remained after front-matter filtering"
                )

            # Chunk
            chunks = chunk_text(full_text)
            if not chunks:
                raise ValueError("No chunks generated from document text")

            # Embed all chunks
            chunk_texts_list = [c["content"] for c in chunks]
            embeddings = embed_texts(chunk_texts_list)

            # Store chunks in pgvector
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

            # Populate tsvector for BM25 / full-text search
            await db.execute(
                text("""
                    UPDATE document_chunks
                    SET search_vector = to_tsvector('english', content)
                    WHERE document_id = :doc_id AND search_vector IS NULL
                """),
                {"doc_id": str(document_id)},
            )

            # Write to Qdrant (Fix 4) — failure is logged but never fatal
            try:
                await _write_to_qdrant(
                    org_id=org_id,
                    chatbot_id=str(doc.chatbot_id),
                    document_id=str(doc.id),
                    chunks=chunks,
                    embeddings=embeddings,
                )
            except Exception as qdrant_err:
                logger.error(
                    "Qdrant write failed for %d chunks to collection state_%s: %s",
                    len(chunks),
                    org_id,
                    qdrant_err,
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
                document_id,
                len(chunks),
                processing_time_ms,
            )

        except Exception as e:
            logger.error("Document processing failed for %s: %s", document_id, e)
            await db.rollback()
            async with async_session() as db2:
                await db2.execute(
                    update(Document)
                    .where(Document.id == document_id)
                    .values(
                        status=DocumentStatus.FAILED,
                        error_message=str(e)[:1000],
                    )
                )
                await db2.commit()
            raise
