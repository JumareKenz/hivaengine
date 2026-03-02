"""
Document ingestion for Clinical PPH knowledge base (Qdrant).

Ingests FAQ and policy documents into Qdrant vector store.

Usage:
    python -m clinical_pph.ingest
    python -m clinical_pph.ingest --clear
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
from pathlib import Path
from typing import Any, Iterable
import uuid

from qdrant_client.models import PointStruct
from sentence_transformers import SentenceTransformer

from app.core.config import settings
from app.rag.utils import extract_text_from_pdf, extract_text_from_docx, chunk_text
from .store import get_client, get_or_create_collection, delete_collection, COLLECTION_NAME

logger = logging.getLogger(__name__)

# Document directories
BASE_DIR = Path(__file__).resolve().parent
DOCS_DIR = BASE_DIR / "docs"


def _iter_files(root: Path) -> Iterable[Path]:
    """Iterate over supported document files."""
    if not root.exists():
        logger.warning(f"Document directory does not exist: {root}")
        return
    for p in root.rglob("*"):
        if p.is_file() and p.suffix.lower() in {".pdf", ".docx", ".txt", ".md", ".jsonl"}:
            yield p


def _read_text_file(p: Path) -> str:
    """Read text from a plain text file."""
    return p.read_text(encoding="utf-8", errors="ignore").strip()


def _load_jsonl(p: Path) -> list[dict[str, Any]]:
    """Load Q&A pairs from JSONL file."""
    items = []
    try:
        with open(p, "r", encoding="utf-8") as f:
            for line_num, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                    items.append(item)
                except json.JSONDecodeError as e:
                    logger.warning(f"Invalid JSON on line {line_num} in {p}: {e}")
    except Exception as e:
        logger.error(f"Error reading JSONL file {p}: {e}")
    return items


def _extract_text(p: Path) -> str:
    """Extract text content from a document file."""
    suffix = p.suffix.lower()
    if suffix == ".pdf":
        try:
            text = extract_text_from_pdf(str(p), use_ocr=False)
            if len(text) < 100:
                logger.info(f"Minimal text from {p.name}, trying OCR...")
                text = extract_text_from_pdf(str(p), use_ocr=True)
            return text
        except Exception as e:
            logger.warning(f"PDF extraction failed for {p.name}: {e}")
            try:
                return extract_text_from_pdf(str(p), use_ocr=True)
            except Exception:
                return ""
    if suffix == ".docx":
        return extract_text_from_docx(str(p))
    if suffix in {".txt", ".md"}:
        return _read_text_file(p)
    if suffix == ".jsonl":
        return ""
    return ""


def _stable_id(*parts: str) -> str:
    """Generate a stable, deterministic ID."""
    return hashlib.md5("::".join(parts).encode("utf-8")).hexdigest()


def ingest(clear: bool = False) -> dict[str, Any]:
    """
    Ingest all documents into Qdrant.

    Args:
        clear: If True, delete existing collection before ingesting

    Returns:
        Dictionary with ingestion status and statistics
    """
    if clear:
        logger.info("Clearing existing collection...")
        delete_collection()

    # Ensure collection exists
    get_or_create_collection()
    client = get_client()

    embedder = SentenceTransformer(
        getattr(settings, "EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")
    )

    documents: list[str] = []
    payloads: list[dict[str, Any]] = []
    ids: list[str] = []

    files_processed = 0
    for p in _iter_files(DOCS_DIR):
        files_processed += 1
        logger.info(f"Processing file {files_processed}: {p.name}")

        # Handle JSONL files (Q&A format)
        if p.suffix.lower() == ".jsonl":
            jsonl_items = _load_jsonl(p)
            logger.info(f"Found {len(jsonl_items)} Q&A pairs in {p.name}")
            for item in jsonl_items:
                question = item.get("question", "").strip()
                answer = item.get("answer", "").strip()
                if not question and not answer:
                    continue

                qa_text = f"Question: {question}\n\nAnswer: {answer}"
                if item.get("section"):
                    qa_text = f"Section: {item.get('section')}\n\n{qa_text}"

                doc_id = _stable_id("clinical_pph", str(p), item.get("intent", ""), question)
                documents.append(qa_text)
                payloads.append({
                    "text": qa_text,
                    "kb_id": "clinical_pph",
                    "source_path": str(p),
                    "doc_type": "qa_pair",
                    "intent": item.get("intent", ""),
                    "section": item.get("section", ""),
                    "question": question[:200],
                })
                ids.append(doc_id)
            continue

        # Handle regular documents
        text = _extract_text(p)
        if not text:
            logger.warning(f"No text extracted from {p.name}")
            continue

        logger.info(f"Extracted {len(text)} characters from {p.name}, chunking...")
        chunks = list(chunk_text(
            text,
            chunk_size=getattr(settings, "RAG_CHUNK_SIZE", 900),
            overlap=getattr(settings, "RAG_CHUNK_OVERLAP", 120),
        ))

        for i, chunk in enumerate(chunks):
            doc_id = _stable_id("clinical_pph", str(p), str(i))
            documents.append(chunk)
            payloads.append({
                "text": chunk,
                "kb_id": "clinical_pph",
                "source_path": str(p),
                "chunk_index": i,
                "doc_type": "document",
                "file_name": p.name,
            })
            ids.append(doc_id)

        logger.info(f"Created {len(chunks)} chunks from {p.name}")

    if not documents:
        logger.warning("No documents found to ingest")
        return {
            "kb_id": "clinical_pph",
            "status": "no_documents",
            "count": 0,
            "files_processed": files_processed,
        }

    logger.info(f"Generating embeddings for {len(documents)} document chunks...")
    embeddings = embedder.encode(documents, show_progress_bar=True).tolist()

    logger.info(f"Storing {len(documents)} documents in Qdrant...")

    # Create points
    points = [
        PointStruct(
            id=idx,
            vector=embedding,
            payload=payload,
        )
        for idx, (embedding, payload) in enumerate(zip(embeddings, payloads))
    ]

    # Upsert in batches
    batch_size = 100
    for i in range(0, len(points), batch_size):
        batch = points[i:i + batch_size]
        client.upsert(collection_name=COLLECTION_NAME, points=batch)
        logger.info(f"Upserted batch {i // batch_size + 1}/{(len(points) - 1) // batch_size + 1}")

    logger.info("Ingestion complete")

    return {
        "kb_id": "clinical_pph",
        "status": "ok",
        "count": len(documents),
        "files_processed": files_processed,
        "collection": COLLECTION_NAME,
    }


def ingest_all() -> dict[str, Any]:
    """Convenience function to ingest all documents."""
    return ingest(clear=False)


def main():
    """CLI entry point."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    )

    parser = argparse.ArgumentParser(description="Ingest Clinical PPH documents into Qdrant")
    parser.add_argument("--clear", action="store_true", help="Clear existing collection")
    args = parser.parse_args()

    result = ingest(clear=args.clear)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
