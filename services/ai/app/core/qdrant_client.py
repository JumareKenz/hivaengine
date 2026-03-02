"""
Shared Qdrant client for all RAG systems.

Provides a singleton Qdrant client with automatic collection management.
Supports both local (file-based) and server modes.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams

logger = logging.getLogger(__name__)

# Default paths
QDRANT_DATA_DIR = Path("/opt/hiva/services/ai/qdrant_data")

# Singleton client
_client: Optional[QdrantClient] = None


def get_qdrant_client(
    path: Optional[Path] = None,
    url: Optional[str] = None,
) -> QdrantClient:
    """
    Get or create the Qdrant client singleton.

    Args:
        path: Local storage path (for file-based mode)
        url: Qdrant server URL (for server mode)

    Returns:
        QdrantClient instance
    """
    global _client

    if _client is not None:
        return _client

    if url:
        # Server mode
        logger.info(f"Connecting to Qdrant server at: {url}")
        _client = QdrantClient(url=url)
    else:
        # Local file-based mode
        storage_path = path or QDRANT_DATA_DIR
        storage_path.mkdir(parents=True, exist_ok=True)
        logger.info(f"Initializing Qdrant with local storage at: {storage_path}")
        _client = QdrantClient(path=str(storage_path))

    return _client


def ensure_collection(
    client: QdrantClient,
    collection_name: str,
    vector_size: int = 384,  # BAAI/bge-small-en-v1.5 dimension
    distance: Distance = Distance.COSINE,
) -> bool:
    """
    Ensure a collection exists with the correct configuration.

    Args:
        client: Qdrant client
        collection_name: Name of the collection
        vector_size: Embedding dimension
        distance: Distance metric

    Returns:
        True if collection was created, False if it already existed
    """
    collections = client.get_collections().collections
    existing_names = [c.name for c in collections]

    if collection_name in existing_names:
        logger.debug(f"Collection '{collection_name}' already exists")
        return False

    logger.info(f"Creating collection '{collection_name}' with vector_size={vector_size}")
    client.create_collection(
        collection_name=collection_name,
        vectors_config=VectorParams(
            size=vector_size,
            distance=distance,
        ),
    )
    return True


def delete_collection(client: QdrantClient, collection_name: str) -> bool:
    """
    Delete a collection if it exists.

    Args:
        client: Qdrant client
        collection_name: Name of the collection

    Returns:
        True if deleted, False if didn't exist
    """
    try:
        client.delete_collection(collection_name)
        logger.info(f"Deleted collection: {collection_name}")
        return True
    except Exception:
        return False


def get_collection_count(client: QdrantClient, collection_name: str) -> int:
    """
    Get the number of points in a collection.

    Args:
        client: Qdrant client
        collection_name: Name of the collection

    Returns:
        Number of points, or 0 if collection doesn't exist
    """
    try:
        info = client.get_collection(collection_name)
        return info.points_count or 0
    except Exception:
        return 0
