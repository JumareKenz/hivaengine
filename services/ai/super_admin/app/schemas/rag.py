"""RAG / Qdrant collection schemas."""

from typing import Dict, List, Optional
from pydantic import BaseModel


class CollectionInfo(BaseModel):
    name: str
    point_count: int
    vector_size: int
    distance: str
    status: str
    disk_data_size: Optional[int] = None
    ram_data_size: Optional[int] = None


class CollectionsResponse(BaseModel):
    collections: List[CollectionInfo]
    total: int


class CreateCollectionRequest(BaseModel):
    name: str
    vector_size: int = 384
    distance: str = "Cosine"


class DeletePointsRequest(BaseModel):
    point_ids: List[str]


class UploadDocumentResponse(BaseModel):
    collection: str
    points_added: int
    filename: str
    message: str


class PointMetadata(BaseModel):
    id: str
    payload: Dict
    score: Optional[float] = None


class SearchRequest(BaseModel):
    query: str
    limit: int = 5
    score_threshold: float = 0.5
