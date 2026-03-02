"""
Retriever for Clinical PPH knowledge base (Qdrant).

Semantic search using sentence transformers and Qdrant vector store.
"""

from __future__ import annotations

import logging
from typing import Optional

from sentence_transformers import SentenceTransformer

from app.core.config import settings
from .store import get_client, get_or_create_collection, COLLECTION_NAME

logger = logging.getLogger(__name__)

_embedder: Optional[SentenceTransformer] = None


def _get_embedder() -> SentenceTransformer:
    """Get or create the embedding model singleton."""
    global _embedder
    if _embedder is None:
        model_name = getattr(settings, "EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")
        logger.info(f"Initializing embedding model: {model_name}")
        _embedder = SentenceTransformer(model_name)
        logger.info(f"Embedding model loaded: {model_name}")
    return _embedder


def retrieve(query: str, k: int = 5) -> str:
    """
    Retrieve relevant documents from the Clinical PPH knowledge base.

    Args:
        query: User query string
        k: Number of documents to retrieve

    Returns:
        Formatted context string with retrieved documents
    """
    query = (query or "").strip()
    if not query:
        logger.warning("Empty query provided to Clinical PPH retriever")
        return ""

    try:
        # Ensure collection exists
        get_or_create_collection()
        client = get_client()

        # Check collection count
        info = client.get_collection(COLLECTION_NAME)
        if info.points_count == 0:
            logger.warning("Clinical PPH collection is empty. Run ingestion first.")
            return ""

        # Generate query embedding
        embedder = _get_embedder()
        query_embedding = embedder.encode([query], show_progress_bar=False).tolist()[0]

        # Search Qdrant using query_points API
        results = client.query_points(
            collection_name=COLLECTION_NAME,
            query=query_embedding,
            limit=max(int(k), 1),
            with_payload=True,
        )

        if not results.points:
            logger.info(f"No documents retrieved for query: '{query[:50]}...'")
            return ""

        # Format results
        parts = []
        for i, hit in enumerate(results.points):
            doc_text = hit.payload.get("text", "")
            if doc_text:
                parts.append(doc_text.strip())
                logger.debug(f"Document {i+1} score: {hit.score:.4f}")

        result = "\n\n---\n\n".join(parts).strip()
        logger.info(f"Retrieved {len(parts)} documents for query: '{query[:50]}...'")
        return result

    except Exception as e:
        logger.error(f"Error retrieving from Clinical PPH: {e}", exc_info=True)
        return ""
