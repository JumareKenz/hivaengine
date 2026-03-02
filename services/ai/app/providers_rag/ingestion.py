"""
Knowledge Ingestion Pipeline for Provider RAG (Qdrant).

Features:
- Schema validation on all entries
- Normalized metadata extraction
- BM25 token preparation
- Embedding generation
- Qdrant storage

Usage:
    python -m app.providers_rag.ingestion --clear
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Generator, Optional

from pydantic import ValidationError
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams
from sentence_transformers import SentenceTransformer

from app.providers_rag.config import provider_rag_config
from app.providers_rag.schemas import (
    DocumentChunk,
    DocumentSource,
    IngestionResult,
    KnowledgeEntry,
)

logger = logging.getLogger(__name__)

# Qdrant configuration
QDRANT_URL = "http://localhost:6333"
COLLECTION_NAME = "providers"
VECTOR_SIZE = 384  # BAAI/bge-small-en-v1.5


class ProviderIngestionPipeline:
    """Production-grade ingestion pipeline for provider knowledge."""

    def __init__(self, config: Optional[Any] = None):
        self.config = config or provider_rag_config
        self._embedder: Optional[SentenceTransformer] = None
        self._qdrant_client: Optional[QdrantClient] = None

    def _get_embedder(self) -> SentenceTransformer:
        """Lazy load the embedding model."""
        if self._embedder is None:
            logger.info(f"Loading embedding model: {self.config.embedding_model}")
            self._embedder = SentenceTransformer(self.config.embedding_model)
            logger.info("Embedding model loaded")
        return self._embedder

    def _get_client(self) -> QdrantClient:
        """Get or create Qdrant client."""
        if self._qdrant_client is None:
            self._qdrant_client = QdrantClient(url=QDRANT_URL)
            logger.info(f"Qdrant client connected to: {QDRANT_URL}")
        return self._qdrant_client

    def _generate_stable_id(self, *parts: str) -> str:
        """Generate a stable, reproducible document ID."""
        key = "::".join(str(p) for p in parts)
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]

    def _tokenize_for_bm25(self, text: str) -> list[str]:
        """Tokenize text for BM25 sparse retrieval."""
        stopwords = {
            "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for",
            "of", "with", "by", "from", "is", "are", "was", "were", "be", "been",
            "being", "have", "has", "had", "do", "does", "did", "will", "would",
            "could", "should", "may", "might", "can", "this", "that", "these",
            "those", "i", "you", "he", "she", "it", "we", "they", "what", "which",
            "who", "when", "where", "why", "how", "all", "each", "every", "both",
            "few", "more", "most", "other", "some", "such", "no", "not", "only",
            "same", "so", "than", "too", "very", "just", "also", "now", "if"
        }
        text = text.lower()
        text = re.sub(r"[^\w\s]", " ", text)
        tokens = text.split()
        return [t for t in tokens if t not in stopwords and len(t) > 2]

    def _load_and_validate_entries(self) -> Generator[KnowledgeEntry, None, None]:
        """Load and validate entries from JSONL files."""
        kb_path = self.config.knowledge_base_path
        jsonl_files = list(kb_path.glob("*.jsonl"))

        if not jsonl_files:
            logger.warning(f"No JSONL files found in: {kb_path}")
            return

        for jsonl_file in jsonl_files:
            logger.info(f"Processing: {jsonl_file}")
            line_num = 0

            with open(jsonl_file, "r", encoding="utf-8") as f:
                for line in f:
                    line_num += 1
                    line = line.strip()

                    if not line or not line.startswith("{"):
                        continue

                    try:
                        data = json.loads(line)
                        entry = KnowledgeEntry(**data)
                        yield entry
                    except json.JSONDecodeError as e:
                        logger.warning(f"JSON decode error in {jsonl_file}:{line_num}: {e}")
                    except ValidationError as e:
                        logger.warning(f"Validation error in {jsonl_file}:{line_num}: {e}")

    def _create_chunk_from_entry(self, entry: KnowledgeEntry, chunk_index: int = 0) -> DocumentChunk:
        """Create a DocumentChunk from a validated KnowledgeEntry."""
        content = f"Question: {entry.question}\n\nAnswer: {entry.answer}"

        if entry.section:
            content = f"Section: {entry.section.replace('_', ' ').title()}\n\n{content}"

        doc_id = self._generate_stable_id(
            entry.source_document,
            entry.section,
            entry.intent,
            entry.question
        )

        source = DocumentSource(
            document_name=entry.source_document,
            section=entry.section.replace("_", " ").title(),
            chunk_index=chunk_index,
        )

        bm25_tokens = self._tokenize_for_bm25(content)

        return DocumentChunk(
            id=doc_id,
            content=content,
            source=source,
            intent=entry.intent,
            section=entry.section,
            original_question=entry.question,
            original_answer=entry.answer,
            bm25_tokens=bm25_tokens,
        )

    def ingest(self, clear: bool = False) -> IngestionResult:
        """Ingest all provider knowledge into Qdrant."""
        start_time = time.time()

        total_entries = 0
        successful_entries = 0
        failed_entries = 0
        validation_errors: list[str] = []
        sections_seen: set[str] = set()
        intents_seen: set[str] = set()

        client = self._get_client()

        # Delete existing collection if requested
        if clear:
            try:
                client.delete_collection(COLLECTION_NAME)
                logger.info(f"Cleared existing collection: {COLLECTION_NAME}")
            except Exception:
                pass

        # Ensure collection exists
        collections = client.get_collections().collections
        existing = [c.name for c in collections]

        if COLLECTION_NAME not in existing:
            logger.info(f"Creating collection: {COLLECTION_NAME}")
            client.create_collection(
                collection_name=COLLECTION_NAME,
                vectors_config=VectorParams(size=VECTOR_SIZE, distance=Distance.COSINE),
            )

        # Prepare chunks
        chunks: list[DocumentChunk] = []

        logger.info("Loading and validating knowledge entries...")
        for entry in self._load_and_validate_entries():
            total_entries += 1

            try:
                chunk = self._create_chunk_from_entry(entry, chunk_index=len(chunks))
                chunks.append(chunk)

                if entry.section:
                    sections_seen.add(entry.section)
                if entry.intent:
                    intents_seen.add(entry.intent)

                successful_entries += 1

            except Exception as e:
                failed_entries += 1
                error_msg = f"Failed to process entry: {entry.question[:50]}... - {e}"
                validation_errors.append(error_msg)
                logger.error(error_msg)

        if not chunks:
            logger.error("No valid chunks to ingest!")
            return IngestionResult(
                status="error",
                total_entries=total_entries,
                successful_entries=0,
                failed_entries=failed_entries,
                validation_errors=validation_errors,
            )

        # Generate embeddings
        logger.info(f"Generating embeddings for {len(chunks)} chunks...")
        embedder = self._get_embedder()

        contents = [c.content for c in chunks]
        embeddings = embedder.encode(
            contents,
            show_progress_bar=True,
            batch_size=32,
            normalize_embeddings=True,
        ).tolist()

        # Create points for Qdrant
        logger.info("Upserting to Qdrant...")

        points = [
            PointStruct(
                id=idx,
                vector=embedding,
                payload={
                    "text": chunk.content,
                    "source_document": chunk.source.document_name,
                    "section": chunk.section,
                    "intent": chunk.intent,
                    "original_question": chunk.original_question or "",
                    "original_answer": (chunk.original_answer or "")[:500],
                    "bm25_tokens": " ".join(chunk.bm25_tokens or []),
                },
            )
            for idx, (chunk, embedding) in enumerate(zip(chunks, embeddings))
        ]

        # Upsert in batches
        batch_size = 100
        try:
            for i in range(0, len(points), batch_size):
                batch = points[i:i + batch_size]
                client.upsert(collection_name=COLLECTION_NAME, points=batch)
                logger.info(f"Upserted batch {i // batch_size + 1}/{(len(points) - 1) // batch_size + 1}")
            logger.info(f"Successfully ingested {len(chunks)} chunks")
        except Exception as e:
            logger.error(f"Failed to upsert to Qdrant: {e}")
            return IngestionResult(
                status="error",
                total_entries=total_entries,
                successful_entries=0,
                failed_entries=total_entries,
                validation_errors=[str(e)],
            )

        elapsed = time.time() - start_time

        return IngestionResult(
            status="ok",
            total_entries=total_entries,
            successful_entries=successful_entries,
            failed_entries=failed_entries,
            validation_errors=validation_errors,
            sections_indexed=sorted(sections_seen),
            intents_indexed=sorted(intents_seen),
            collection_name=COLLECTION_NAME,
            ingestion_time_seconds=elapsed,
        )


def main():
    """CLI entry point."""
    import argparse

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    )

    parser = argparse.ArgumentParser(description="Ingest provider knowledge into Qdrant")
    parser.add_argument("--clear", action="store_true", help="Clear existing collection")
    args = parser.parse_args()

    pipeline = ProviderIngestionPipeline()
    result = pipeline.ingest(clear=args.clear)

    print(json.dumps(result.model_dump(), indent=2, default=str))


if __name__ == "__main__":
    main()
