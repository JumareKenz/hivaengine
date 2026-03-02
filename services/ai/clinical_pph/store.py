"""
Vector store for Clinical PPH knowledge base (Qdrant).

Provides persistent vector storage using Qdrant for the Clinical PPH KB.
"""

from __future__ import annotations

import logging
from typing import Optional

from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams

logger = logging.getLogger(__name__)

# Collection configuration
COLLECTION_NAME = "clinical_pph"
VECTOR_SIZE = 384  # BAAI/bge-small-en-v1.5

# Qdrant server URL
QDRANT_URL = "http://localhost:6333"

_client: Optional[QdrantClient] = None


def get_client() -> QdrantClient:
    """Get or create the Qdrant client."""
    global _client
    if _client is None:
        _client = QdrantClient(url=QDRANT_URL)
        logger.info(f"Qdrant client connected to: {QDRANT_URL}")
    return _client


def get_or_create_collection() -> str:
    """
    Ensure the Clinical PPH collection exists.

    Returns:
        Collection name
    """
    client = get_client()
    collections = client.get_collections().collections
    existing = [c.name for c in collections]

    if COLLECTION_NAME not in existing:
        logger.info(f"Creating collection: {COLLECTION_NAME}")
        client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=VectorParams(
                size=VECTOR_SIZE,
                distance=Distance.COSINE,
            ),
        )
    return COLLECTION_NAME


def delete_collection():
    """Delete the Clinical PPH collection."""
    client = get_client()
    try:
        client.delete_collection(COLLECTION_NAME)
        logger.info(f"Deleted collection: {COLLECTION_NAME}")
    except Exception:
        pass


def get_collection_count() -> int:
    """Get the number of documents in the collection."""
    try:
        client = get_client()
        info = client.get_collection(COLLECTION_NAME)
        return info.points_count or 0
    except Exception:
        return 0
