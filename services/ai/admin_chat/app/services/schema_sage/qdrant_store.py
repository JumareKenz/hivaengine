"""
Qdrant vector store operations for Schema Sage.

One collection per org: hiva_{org_id}_schema
All connections for an org share the collection; discriminated by connection_id filter.

Embedding model: BAAI/bge-small-en-v1.5 (384d, already used across HIVA).
"""
from __future__ import annotations

import logging
import uuid
from functools import lru_cache
from typing import Any, Dict, List, Optional

logger = logging.getLogger("hiva.sage.qdrant")

QDRANT_URL = "http://localhost:6333"
VECTOR_SIZE = 384
EMBED_MODEL = "BAAI/bge-small-en-v1.5"
COLLECTION_TOP_K = 15   # raw Qdrant hits before dedup


@lru_cache(maxsize=1)
def _get_encoder():
    """Lazy-load sentence-transformers model (cached after first call)."""
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(EMBED_MODEL)


def _embed(text: str) -> List[float]:
    model = _get_encoder()
    vec = model.encode(text, normalize_embeddings=True)
    return vec.tolist()


def _collection_name(org_id: str) -> str:
    # Sanitise org_id to be safe as a Qdrant collection name
    safe = org_id.replace("-", "_")
    return f"hiva_{safe}_schema"


def _get_client():
    from qdrant_client import QdrantClient
    return QdrantClient(url=QDRANT_URL, timeout=10, check_compatibility=False)


def ensure_collection(org_id: str) -> None:
    """Create collection if it doesn't exist. Idempotent."""
    from qdrant_client.models import Distance, VectorParams, PayloadSchemaType
    name = _collection_name(org_id)
    client = _get_client()
    existing = {c.name for c in client.get_collections().collections}
    if name not in existing:
        client.create_collection(
            collection_name=name,
            vectors_config=VectorParams(size=VECTOR_SIZE, distance=Distance.COSINE),
        )
        # Create payload indexes for fast filtering
        try:
            client.create_payload_index(
                collection_name=name,
                field_name="connection_id",
                field_schema=PayloadSchemaType.KEYWORD,
            )
            client.create_payload_index(
                collection_name=name,
                field_name="onboarding_status",
                field_schema=PayloadSchemaType.KEYWORD,
            )
            client.create_payload_index(
                collection_name=name,
                field_name="point_type",
                field_schema=PayloadSchemaType.KEYWORD,
            )
        except Exception as exc:
            logger.debug("Payload index creation: %s", exc)
        logger.info("Created Qdrant collection %s", name)
    else:
        logger.debug("Qdrant collection %s already exists", name)


def upsert_table_points(
    org_id: str,
    connection_id: str,
    entries: List[Any],  # List[SemanticMapEntry]
) -> None:
    """Embed and upsert one Qdrant point per table mapping."""
    from qdrant_client.models import PointStruct

    name = _collection_name(org_id)
    client = _get_client()
    points: List[PointStruct] = []

    for entry in entries:
        # Build embedding text from semantic content
        text_parts = [entry.logical_entity, entry.description]
        text_parts += entry.example_questions[:3]
        col_labels = " ".join(
            f"{c.logical_name} {c.business_label}"
            for c in entry.columns if not c.is_pii
        )
        text_parts.append(col_labels)
        embed_text = " | ".join(p for p in text_parts if p).strip()
        if not embed_text:
            embed_text = entry.physical_table

        try:
            vector = _embed(embed_text)
        except Exception as exc:
            logger.warning("Embedding failed for table %s: %s", entry.physical_table, exc)
            continue

        avg_confidence = (
            sum(c.confidence_score for c in entry.columns) / len(entry.columns)
            if entry.columns else 0.5
        )

        point_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{connection_id}:{entry.physical_table}"))
        points.append(PointStruct(
            id=point_id,
            vector=vector,
            payload={
                "connection_id": connection_id,
                "org_id": org_id,
                "physical_table": entry.physical_table,
                "physical_column": None,
                "logical_entity": entry.logical_entity,
                "business_label": None,
                "description": entry.description,
                "domain_tags": entry.domain_tags,
                "confidence_score": avg_confidence,
                "is_pii": False,
                "is_metric": False,
                "point_type": "table",
                "onboarding_status": entry.onboarding_status,
            },
        ))

    if points:
        client.upsert(collection_name=name, points=points, wait=True)
        logger.info("Upserted %d table points to %s", len(points), name)


def upsert_example_points(
    org_id: str,
    connection_id: str,
    examples: List[Dict[str, Any]],
) -> List[str]:
    """Embed and upsert few-shot example points. Returns list of point IDs."""
    from qdrant_client.models import PointStruct

    name = _collection_name(org_id)
    client = _get_client()
    point_ids: List[str] = []

    for ex in examples:
        question = ex.get("question", "")
        if not question:
            continue
        try:
            vector = _embed(question)
        except Exception as exc:
            logger.warning("Example embedding failed: %s", exc)
            continue

        point_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{connection_id}:example:{question}"))
        client.upsert(
            collection_name=name,
            points=[PointStruct(
                id=point_id,
                vector=vector,
                payload={
                    "connection_id": connection_id,
                    "org_id": org_id,
                    "physical_table": None,
                    "physical_column": None,
                    "logical_entity": None,
                    "business_label": None,
                    "description": question,
                    "point_type": "example",
                    "onboarding_status": "wizard_complete",
                    "sql_query": ex.get("sql", ""),
                    "explanation": ex.get("explanation", ""),
                },
            )],
            wait=True,
        )
        point_ids.append(point_id)

    return point_ids


def search_tables(
    org_id: str,
    connection_id: str,
    query: str,
    top_k: int = COLLECTION_TOP_K,
    exclude_stale: bool = True,
) -> List[Dict[str, Any]]:
    """
    Semantic search for relevant tables. Returns scored payload dicts.
    Filters to the org's collection and the specific connection.
    """
    from qdrant_client.models import Filter, FieldCondition, MatchValue, MatchAny

    name = _collection_name(org_id)
    client = _get_client()

    # Check collection exists
    existing = {c.name for c in client.get_collections().collections}
    if name not in existing:
        return []

    try:
        query_vector = _embed(query)
    except Exception as exc:
        logger.warning("Query embedding failed: %s", exc)
        return []

    must = [
        FieldCondition(key="connection_id", match=MatchValue(value=connection_id)),
        FieldCondition(key="point_type", match=MatchValue(value="table")),
    ]
    if exclude_stale:
        must.append(
            FieldCondition(
                key="onboarding_status",
                match=MatchAny(any=["auto_mapped", "wizard_complete"]),
            )
        )

    try:
        response = client.query_points(
            collection_name=name,
            query=query_vector,
            query_filter=Filter(must=must),
            limit=top_k,
            with_payload=True,
        )
    except Exception as exc:
        logger.warning("Qdrant search failed: %s", exc)
        return []

    return [
        {"score": r.score, **r.payload}
        for r in response.points
        if r.payload
    ]


def search_examples(
    org_id: str,
    connection_id: str,
    query: str,
    top_n: int = 3,
) -> List[Dict[str, Any]]:
    """Search for similar few-shot examples."""
    from qdrant_client.models import Filter, FieldCondition, MatchValue

    name = _collection_name(org_id)
    client = _get_client()

    existing = {c.name for c in client.get_collections().collections}
    if name not in existing:
        return []

    try:
        query_vector = _embed(query)
        response = client.query_points(
            collection_name=name,
            query=query_vector,
            query_filter=Filter(must=[
                FieldCondition(key="connection_id", match=MatchValue(value=connection_id)),
                FieldCondition(key="point_type", match=MatchValue(value="example")),
            ]),
            limit=top_n,
            with_payload=True,
        )
        return [
            {
                "question": r.payload.get("description", ""),
                "sql": r.payload.get("sql_query", ""),
                "explanation": r.payload.get("explanation", ""),
                "score": r.score,
            }
            for r in response.points
            if r.payload
        ]
    except Exception as exc:
        logger.warning("Example search failed: %s", exc)
        return []


def delete_connection_points(org_id: str, connection_id: str) -> None:
    """Remove all Qdrant points for a specific connection (on revoke)."""
    from qdrant_client.models import Filter, FieldCondition, MatchValue

    name = _collection_name(org_id)
    client = _get_client()
    existing = {c.name for c in client.get_collections().collections}
    if name not in existing:
        return

    try:
        from qdrant_client.models import FilterSelector
        client.delete(
            collection_name=name,
            points_selector=FilterSelector(filter=Filter(must=[
                FieldCondition(key="connection_id", match=MatchValue(value=connection_id)),
            ])),
        )
        logger.info("Deleted Qdrant points for conn_id=%s", connection_id)
    except Exception as exc:
        logger.warning("Failed to delete Qdrant points for %s: %s", connection_id, exc)


def mark_stale(org_id: str, connection_id: str, physical_table: str) -> None:
    """Mark a table's Qdrant point as stale so it's excluded from retrieval."""
    from qdrant_client.models import Filter, FieldCondition, MatchValue

    name = _collection_name(org_id)
    client = _get_client()
    existing = {c.name for c in client.get_collections().collections}
    if name not in existing:
        return

    point_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{connection_id}:{physical_table}"))
    try:
        from qdrant_client.models import PointIdsList
        client.set_payload(
            collection_name=name,
            payload={"onboarding_status": "stale"},
            points=PointIdsList(points=[point_id]),
        )
    except Exception as exc:
        logger.debug("mark_stale failed for %s.%s: %s", connection_id, physical_table, exc)
