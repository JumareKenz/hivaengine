"""
BAAI/bge-small-en-v1.5 embedding singleton.
Shared across document processing and query time.
"""

import logging
from typing import List

import numpy as np
from sentence_transformers import SentenceTransformer

from app.core.config import settings

logger = logging.getLogger(__name__)

_model: SentenceTransformer | None = None


def get_embedding_model() -> SentenceTransformer:
    global _model
    if _model is None:
        logger.info("Loading embedding model: %s", settings.EMBEDDING_MODEL)
        _model = SentenceTransformer(settings.EMBEDDING_MODEL)
        logger.info("Embedding model loaded (dim=%d)", settings.EMBEDDING_DIMENSION)
    return _model


def embed_texts(texts: List[str]) -> np.ndarray:
    """Embed a list of texts. Returns (N, 384) ndarray."""
    model = get_embedding_model()
    return model.encode(texts, normalize_embeddings=True, show_progress_bar=False)


def embed_query(text: str) -> np.ndarray:
    """Embed a single query string. Returns (384,) ndarray."""
    model = get_embedding_model()
    return model.encode(text, normalize_embeddings=True, show_progress_bar=False)
