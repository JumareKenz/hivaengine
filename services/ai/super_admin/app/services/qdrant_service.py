"""Qdrant collection management helpers."""

import logging
from typing import Any, List, Optional

from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    PointIdsList,
    PointStruct,
    VectorParams,
)

from app.core.config import settings

logger = logging.getLogger(__name__)


def get_client() -> QdrantClient:
    return QdrantClient(host=settings.QDRANT_HOST, port=settings.QDRANT_PORT,
                        check_compatibility=False)


def list_collections() -> list[dict]:
    client = get_client()
    collections = []
    for col in client.get_collections().collections:
        try:
            info = client.get_collection(col.name)
            collections.append({
                "name": col.name,
                "point_count": info.points_count or 0,
                "vector_size": info.config.params.vectors.size
                    if hasattr(info.config.params.vectors, "size")
                    else settings.EMBEDDING_DIMENSION,
                "distance": str(
                    info.config.params.vectors.distance
                    if hasattr(info.config.params.vectors, "distance")
                    else Distance.COSINE
                ),
                "status": str(info.status),
                "disk_data_size": getattr(info, "disk_data_size", None),
                "ram_data_size": getattr(info, "ram_data_size", None),
            })
        except Exception as e:
            logger.warning("Could not get info for collection %s: %s", col.name, e)
            collections.append({
                "name": col.name,
                "point_count": 0,
                "vector_size": settings.EMBEDDING_DIMENSION,
                "distance": "Cosine",
                "status": "unknown",
                "disk_data_size": None,
                "ram_data_size": None,
            })
    return collections


def create_collection(name: str, vector_size: int = 384, distance: str = "Cosine") -> None:
    client = get_client()
    dist_map = {"Cosine": Distance.COSINE, "Dot": Distance.DOT, "Euclidean": Distance.EUCLID}
    dist = dist_map.get(distance, Distance.COSINE)
    client.create_collection(
        collection_name=name,
        vectors_config=VectorParams(size=vector_size, distance=dist),
    )


def delete_collection(name: str) -> None:
    client = get_client()
    client.delete_collection(collection_name=name)


def delete_points(collection: str, point_ids: list[str]) -> int:
    client = get_client()
    client.delete(
        collection_name=collection,
        points_selector=PointIdsList(points=point_ids),
    )
    return len(point_ids)


def upsert_points(collection: str, points: list[PointStruct]) -> int:
    client = get_client()
    client.upsert(collection_name=collection, points=points)
    return len(points)


def search_points(collection: str, vector: list[float], limit: int = 5,
                  score_threshold: float = 0.5) -> list[dict]:
    client = get_client()
    results = client.search(
        collection_name=collection,
        query_vector=vector,
        limit=limit,
        score_threshold=score_threshold,
        with_payload=True,
    )
    return [{"id": str(r.id), "payload": r.payload, "score": r.score} for r in results]
