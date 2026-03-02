"""
Hybrid Retrieval Engine for Provider RAG (Qdrant).

Combines dense (semantic) and sparse (BM25) retrieval.

Features:
- Dense retrieval using SentenceTransformer + Qdrant
- Sparse retrieval using BM25 keyword matching
- Reciprocal Rank Fusion (RRF) for combining results
- Confidence scoring and thresholding
"""

from __future__ import annotations

import logging
import math
import re
import time
from collections import defaultdict
from typing import Any, Optional

from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams
from sentence_transformers import SentenceTransformer

from app.providers_rag.config import provider_rag_config
from app.providers_rag.schemas import (
    ConfidenceLevel,
    DocumentChunk,
    DocumentSource,
    RetrievalResult,
)

logger = logging.getLogger(__name__)

# Qdrant server
QDRANT_URL = "http://localhost:6333"
COLLECTION_NAME = "providers"
VECTOR_SIZE = 384  # BAAI/bge-small-en-v1.5


class BM25Index:
    """Simple BM25 implementation for sparse retrieval."""

    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self.doc_ids: list[str] = []
        self.doc_tokens: list[list[str]] = []
        self.doc_lengths: list[int] = []
        self.avg_doc_length: float = 0.0
        self.inverted_index: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self.doc_freqs: dict[str, int] = defaultdict(int)
        self.n_docs: int = 0
        self.is_built: bool = False

    def _tokenize(self, text: str) -> list[str]:
        """Simple tokenization for BM25."""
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

    def build_index(
        self,
        doc_ids: list[str],
        documents: list[str],
        precomputed_tokens: Optional[list[list[str]]] = None
    ):
        """Build the BM25 index from documents."""
        self.doc_ids = doc_ids
        self.n_docs = len(documents)

        if precomputed_tokens:
            self.doc_tokens = precomputed_tokens
        else:
            self.doc_tokens = [self._tokenize(doc) for doc in documents]

        self.doc_lengths = [len(tokens) for tokens in self.doc_tokens]
        self.avg_doc_length = sum(self.doc_lengths) / self.n_docs if self.n_docs > 0 else 0

        self.inverted_index.clear()
        self.doc_freqs.clear()

        for doc_idx, tokens in enumerate(self.doc_tokens):
            term_freqs: dict[str, int] = defaultdict(int)
            for token in tokens:
                term_freqs[token] += 1

            for term, freq in term_freqs.items():
                self.inverted_index[term].append((doc_idx, freq))
                self.doc_freqs[term] += 1

        self.is_built = True
        logger.info(f"BM25 index built: {self.n_docs} docs, {len(self.inverted_index)} terms")

    def search(self, query: str, top_k: int = 10) -> list[tuple[str, float]]:
        """Search and return top-k documents with BM25 scores."""
        if not self.is_built:
            return []

        query_tokens = self._tokenize(query)
        if not query_tokens:
            return []

        scores: dict[int, float] = defaultdict(float)

        for term in query_tokens:
            if term not in self.inverted_index:
                continue

            df = self.doc_freqs[term]
            idf = math.log((self.n_docs - df + 0.5) / (df + 0.5) + 1)

            for doc_idx, tf in self.inverted_index[term]:
                doc_len = self.doc_lengths[doc_idx]
                numerator = tf * (self.k1 + 1)
                denominator = tf + self.k1 * (1 - self.b + self.b * doc_len / self.avg_doc_length)
                scores[doc_idx] += idf * (numerator / denominator)

        sorted_results = sorted(scores.items(), key=lambda x: x[1], reverse=True)[:top_k]
        return [(self.doc_ids[doc_idx], score) for doc_idx, score in sorted_results]


class HybridRetriever:
    """Hybrid retriever combining dense (Qdrant) and sparse (BM25) retrieval."""

    def __init__(self, config: Optional[Any] = None):
        self.config = config or provider_rag_config
        self._embedder: Optional[SentenceTransformer] = None
        self._qdrant_client: Optional[QdrantClient] = None
        self._bm25_index: Optional[BM25Index] = None
        self._is_initialized: bool = False

    def _get_embedder(self) -> SentenceTransformer:
        """Lazy load the embedding model."""
        if self._embedder is None:
            logger.info(f"Loading embedding model: {self.config.embedding_model}")
            self._embedder = SentenceTransformer(self.config.embedding_model)
            logger.info("Embedding model loaded successfully")
        return self._embedder

    def _get_client(self) -> QdrantClient:
        """Get the Qdrant client."""
        if self._qdrant_client is None:
            self._qdrant_client = QdrantClient(url=QDRANT_URL)
            logger.info(f"Qdrant client connected to: {QDRANT_URL}")
        return self._qdrant_client

    def _ensure_collection(self):
        """Ensure the collection exists."""
        client = self._get_client()
        collections = client.get_collections().collections
        existing = [c.name for c in collections]

        if COLLECTION_NAME not in existing:
            logger.info(f"Creating collection: {COLLECTION_NAME}")
            client.create_collection(
                collection_name=COLLECTION_NAME,
                vectors_config=VectorParams(size=VECTOR_SIZE, distance=Distance.COSINE),
            )

    def initialize(self):
        """Initialize the retriever by building the BM25 index."""
        if self._is_initialized:
            return

        logger.info("Initializing hybrid retriever...")
        self._ensure_collection()
        client = self._get_client()

        # Check collection count
        try:
            info = client.get_collection(COLLECTION_NAME)
            count = info.points_count or 0
        except Exception:
            count = 0

        if count == 0:
            logger.warning("Collection is empty - run ingestion first")
            self._is_initialized = True
            return

        # Fetch all documents for BM25 index
        logger.info(f"Building BM25 index from {count} documents...")

        result = client.scroll(
            collection_name=COLLECTION_NAME,
            limit=count,
            with_payload=True,
            with_vectors=False,
        )

        points = result[0]
        doc_ids = [str(p.id) for p in points]
        documents = [p.payload.get("text", "") for p in points]

        # Check for precomputed BM25 tokens
        precomputed = None
        if points and points[0].payload.get("bm25_tokens"):
            precomputed = [p.payload.get("bm25_tokens", "").split() for p in points]

        self._bm25_index = BM25Index()
        self._bm25_index.build_index(doc_ids, documents, precomputed)

        self._is_initialized = True
        logger.info("Hybrid retriever initialized")

    def _determine_confidence(self, scores: list[float]) -> ConfidenceLevel:
        """Determine confidence level based on scores."""
        if not scores:
            return ConfidenceLevel.NONE

        top_score = max(scores)
        if top_score >= self.config.high_confidence_threshold:
            return ConfidenceLevel.HIGH
        elif top_score >= self.config.medium_confidence_threshold:
            return ConfidenceLevel.MEDIUM
        elif top_score >= self.config.min_similarity_threshold:
            return ConfidenceLevel.LOW
        return ConfidenceLevel.NONE

    def _reciprocal_rank_fusion(
        self,
        dense_results: list[tuple[str, float]],
        sparse_results: list[tuple[str, float]],
        k: int = 60,
    ) -> list[tuple[str, float]]:
        """Combine dense and sparse results using RRF."""
        rrf_scores: dict[str, float] = defaultdict(float)
        dense_weight = self.config.dense_weight
        sparse_weight = self.config.bm25_weight

        for rank, (doc_id, _) in enumerate(dense_results, 1):
            rrf_scores[doc_id] += dense_weight * (1 / (k + rank))

        for rank, (doc_id, _) in enumerate(sparse_results, 1):
            rrf_scores[doc_id] += sparse_weight * (1 / (k + rank))

        return sorted(rrf_scores.items(), key=lambda x: x[1], reverse=True)

    def retrieve(self, query: str, top_k: Optional[int] = None) -> RetrievalResult:
        """Retrieve relevant documents using hybrid search."""
        start_time = time.time()

        if not query or not query.strip():
            return RetrievalResult(
                query="",
                confidence=ConfidenceLevel.NONE,
                retrieval_time_ms=0,
            )

        query = query.strip()
        top_k = top_k or self.config.retrieval_top_k

        if not self._is_initialized:
            self.initialize()

        client = self._get_client()

        # Check collection
        try:
            info = client.get_collection(COLLECTION_NAME)
            if info.points_count == 0:
                return RetrievalResult(
                    query=query,
                    confidence=ConfidenceLevel.NONE,
                    retrieval_time_ms=(time.time() - start_time) * 1000,
                )
        except Exception:
            return RetrievalResult(
                query=query,
                confidence=ConfidenceLevel.NONE,
                retrieval_time_ms=(time.time() - start_time) * 1000,
            )

        # === DENSE RETRIEVAL ===
        embedder = self._get_embedder()
        query_embedding = embedder.encode(
            [query],
            normalize_embeddings=True,
            show_progress_bar=False,
        ).tolist()[0]

        dense_results = client.query_points(
            collection_name=COLLECTION_NAME,
            query=query_embedding,
            limit=top_k * 2,
            with_payload=True,
        )

        dense_ranked = [(str(hit.id), hit.score) for hit in dense_results.points]
        dense_map = {str(hit.id): hit for hit in dense_results.points}

        # === SPARSE RETRIEVAL ===
        sparse_ranked = []
        if self._bm25_index and self._bm25_index.is_built:
            sparse_ranked = self._bm25_index.search(query, top_k=top_k * 2)

        # === HYBRID FUSION ===
        if sparse_ranked:
            fused_results = self._reciprocal_rank_fusion(dense_ranked, sparse_ranked)
        else:
            fused_results = dense_ranked

        # Get top-k fused results
        final_doc_ids = [doc_id for doc_id, _ in fused_results[:top_k]]

        # Collect final chunks
        chunks: list[DocumentChunk] = []
        scores: list[float] = []

        for doc_id in final_doc_ids:
            if doc_id in dense_map:
                hit = dense_map[doc_id]
                sim = hit.score

                if sim < self.config.min_similarity_threshold:
                    continue

                payload = hit.payload or {}
                chunk = DocumentChunk(
                    id=doc_id,
                    content=payload.get("text", ""),
                    source=DocumentSource(
                        document_name=payload.get("source_document", "Unknown"),
                        section=payload.get("section", ""),
                        chunk_index=0,
                    ),
                    intent=payload.get("intent", ""),
                    section=payload.get("section", ""),
                    original_question=payload.get("original_question"),
                    original_answer=payload.get("original_answer"),
                )

                chunks.append(chunk)
                scores.append(sim)

        chunks = chunks[:self.config.max_context_docs]
        scores = scores[:self.config.max_context_docs]

        confidence = self._determine_confidence(scores)
        elapsed_ms = (time.time() - start_time) * 1000

        return RetrievalResult(
            query=query,
            chunks=chunks,
            scores=scores,
            confidence=confidence,
            dense_scores=scores[:len(chunks)] if chunks else None,
            retrieval_time_ms=elapsed_ms,
        )

    async def retrieve_async(self, query: str, top_k: Optional[int] = None) -> RetrievalResult:
        """Async wrapper for retrieve."""
        import asyncio
        return await asyncio.get_event_loop().run_in_executor(
            None, lambda: self.retrieve(query, top_k)
        )
