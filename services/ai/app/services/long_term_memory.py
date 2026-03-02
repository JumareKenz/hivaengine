"""
Cross-Session Long-Term Memory Service.

Provides persistent, anonymized user memory using Qdrant vector store:
- Stores session summaries keyed by user_hash (NOT user_id)
- Retrieves relevant past context for new sessions
- NDPR compliant: irreversible hashing, no PII, retention limits
- Respects state isolation for multi-tenant scenarios

Usage:
    from app.services.long_term_memory import ltm
    
    # Store after session ends
    await ltm.store_session_summary(
        user_id="user@example.com",
        session_id="sess_123",
        summary="User asked about malaria treatment options",
        topics=["malaria", "treatment"],
        state_code="osun"
    )
    
    # Retrieve in new session
    memories = await ltm.retrieve_relevant_memories(
        user_id="user@example.com",
        query="What drugs treat malaria?",
        state_code="osun"
    )
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any

from qdrant_client import QdrantClient
from qdrant_client.models import (
    PointStruct, 
    VectorParams, 
    Distance,
    Filter,
    FieldCondition,
    MatchValue
)

from app.core.config import settings

logger = logging.getLogger(__name__)


class LongTermMemory:
    """
    Persistent user memory using Qdrant vector store.
    
    Privacy features:
    - User IDs hashed with salt (irreversible)
    - No PII in stored payloads
    - Automatic expiration (90 days default)
    - State isolation enforced
    """
    
    COLLECTION_NAME = "user_memories"
    VECTOR_SIZE = 384  # bge-small-en-v1.5 dimension
    
    def __init__(self):
        self.client = QdrantClient(
            host=settings.QDRANT_HOST,
            port=settings.QDRANT_PORT
        )
        self.salt = settings.MEMORY_SALT
        self.retention_days = settings.MEMORY_RETENTION_DAYS
        self._ensure_collection()
    
    def _ensure_collection(self):
        """Create collection if not exists."""
        try:
            collections = self.client.get_collections().collections
            exists = any(c.name == self.COLLECTION_NAME for c in collections)
            
            if not exists:
                self.client.create_collection(
                    collection_name=self.COLLECTION_NAME,
                    vectors_config=VectorParams(
                        size=self.VECTOR_SIZE,
                        distance=Distance.COSINE
                    )
                )
                logger.info(f"Created LTM collection: {self.COLLECTION_NAME}")
        except Exception as e:
            logger.error(f"Failed to ensure collection: {e}")
            raise
    
    def _generate_user_hash(self, user_id: str) -> str:
        """
        Generate anonymous hash for user.
        
        NDPR compliant:
        - Irreversible (SHA256)
        - Salted (prevents rainbow table attacks)
        - Truncated (reduces collision risk while maintaining anonymity)
        """
        if not user_id:
            return ""
        combined = f"{user_id}:{self.salt}"
        return hashlib.sha256(combined.encode()).hexdigest()[:32]
    
    async def store_session_summary(
        self,
        user_id: str,
        session_id: str,
        summary: str,
        topics: List[str],
        state_code: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None
    ) -> bool:
        """
        Store session summary for long-term memory.
        
        Args:
            user_id: Original user identifier (will be hashed)
            session_id: Unique session identifier
            summary: Text summary of session (NO PII)
            topics: List of topics discussed
            state_code: State/tenant code for isolation
            metadata: Optional additional metadata (must not contain PII)
            
        Returns:
            True if stored successfully
        """
        try:
            user_hash = self._generate_user_hash(user_id)
            if not user_hash:
                return False
            
            # Generate embedding for summary
            embedding = await self._embed_text(summary)
            
            # Calculate expiration
            expires_at = datetime.utcnow() + timedelta(days=self.retention_days)
            
            # Build payload (NO PII)
            payload = {
                "user_hash": user_hash,
                "session_id": session_id,
                "summary": summary,
                "topics": topics,
                "state_code": state_code or "",
                "created_at": datetime.utcnow().isoformat(),
                "expires_at": expires_at.isoformat(),
                "metadata": metadata or {}
            }
            
            # Use deterministic ID based on user_hash + session_id
            point_id = hashlib.md5(f"{user_hash}:{session_id}".encode()).hexdigest()
            
            self.client.upsert(
                collection_name=self.COLLECTION_NAME,
                points=[PointStruct(
                    id=point_id,
                    vector=embedding,
                    payload=payload
                )]
            )
            
            logger.debug(f"Stored LTM for user_hash {user_hash[:8]}..., session {session_id}")
            return True
            
        except Exception as e:
            logger.error(f"Failed to store session summary: {e}")
            return False
    
    async def retrieve_relevant_memories(
        self,
        user_id: str,
        query: str,
        state_code: Optional[str] = None,
        limit: int = 3,
        min_relevance: float = 0.7
    ) -> List[Dict[str, Any]]:
        """
        Retrieve relevant past session summaries.
        
        Args:
            user_id: Original user identifier
            query: Current query to find relevant memories for
            state_code: Current state (enforces isolation)
            limit: Maximum memories to return
            min_relevance: Minimum similarity score (0-1)
            
        Returns:
            List of memory dicts with summary, topics, timestamp
        """
        try:
            user_hash = self._generate_user_hash(user_id)
            if not user_hash:
                return []
            
            # Generate query embedding
            query_embedding = await self._embed_text(query)
            
            # Build filter for user_hash and expiration
            must_conditions = [
                FieldCondition(key="user_hash", match=MatchValue(value=user_hash))
            ]
            
            # Search
            results = self.client.search(
                collection_name=self.COLLECTION_NAME,
                query_vector=query_embedding,
                query_filter=Filter(must=must_conditions),
                limit=limit * 2,  # Fetch extra for filtering
                with_payload=True
            )
            
            # Filter and process results
            memories = []
            now = datetime.utcnow()
            
            for result in results:
                payload = result.payload
                
                # Check expiration
                expires_at = datetime.fromisoformat(payload["expires_at"])
                if now > expires_at:
                    continue
                
                # Check relevance
                if result.score < min_relevance:
                    continue
                
                # State isolation check
                mem_state = payload.get("state_code", "")
                if state_code and mem_state and mem_state != state_code:
                    continue
                
                memories.append({
                    "summary": payload["summary"],
                    "topics": payload["topics"],
                    "relevance": result.score,
                    "timestamp": payload["created_at"],
                    "state_code": mem_state
                })
                
                if len(memories) >= limit:
                    break
            
            logger.debug(f"Retrieved {len(memories)} memories for user_hash {user_hash[:8]}...")
            return memories
            
        except Exception as e:
            logger.error(f"Failed to retrieve memories: {e}")
            return []
    
    async def get_user_memory_stats(
        self,
        user_id: str
    ) -> Dict[str, Any]:
        """Get statistics about user's stored memories."""
        try:
            user_hash = self._generate_user_hash(user_id)
            if not user_hash:
                return {"count": 0}
            
            # Scroll all points for user
            results = self.client.scroll(
                collection_name=self.COLLECTION_NAME,
                scroll_filter=Filter(
                    must=[FieldCondition(key="user_hash", match=MatchValue(value=user_hash))]
                ),
                limit=1000
            )[0]
            
            total = len(results)
            expired = sum(
                1 for r in results 
                if datetime.utcnow() > datetime.fromisoformat(r.payload["expires_at"])
            )
            
            return {
                "count": total,
                "expired": expired,
                "active": total - expired
            }
            
        except Exception as e:
            logger.error(f"Failed to get memory stats: {e}")
            return {"count": 0, "error": str(e)}
    
    async def delete_user_memories(self, user_id: str) -> bool:
        """
        Delete all memories for a user (GDPR/NDPR right to erasure).
        
        Args:
            user_id: User to delete memories for
            
        Returns:
            True if deletion successful
        """
        try:
            user_hash = self._generate_user_hash(user_id)
            if not user_hash:
                return False
            
            self.client.delete(
                collection_name=self.COLLECTION_NAME,
                points_selector=Filter(
                    must=[FieldCondition(key="user_hash", match=MatchValue(value=user_hash))]
                )
            )
            
            logger.info(f"Deleted all memories for user_hash {user_hash[:8]}...")
            return True
            
        except Exception as e:
            logger.error(f"Failed to delete memories: {e}")
            return False
    
    async def cleanup_expired(self) -> int:
        """
        Remove expired memories (run periodically).
        
        Returns:
            Number of memories deleted
        """
        try:
            # This is a simplified cleanup - in production, use batch operations
            all_points = self.client.scroll(
                collection_name=self.COLLECTION_NAME,
                limit=10000
            )[0]
            
            now = datetime.utcnow()
            expired_ids = [
                p.id for p in all_points
                if now > datetime.fromisoformat(p.payload["expires_at"])
            ]
            
            if expired_ids:
                self.client.delete(
                    collection_name=self.COLLECTION_NAME,
                    points_selector=expired_ids
                )
                logger.info(f"Cleaned up {len(expired_ids)} expired memories")
            
            return len(expired_ids)
            
        except Exception as e:
            logger.error(f"Cleanup failed: {e}")
            return 0
    
    async def _embed_text(self, text: str) -> List[float]:
        """Generate embedding using sentence-transformers."""
        try:
            from sentence_transformers import SentenceTransformer
            
            # Use singleton pattern for model
            if not hasattr(self, '_embedding_model'):
                self._embedding_model = SentenceTransformer(settings.EMBEDDING_MODEL)
            
            embedding = self._embedding_model.encode(text, convert_to_numpy=True)
            return embedding.tolist()
            
        except Exception as e:
            logger.error(f"Embedding failed: {e}")
            # Return zero vector as fallback
            return [0.0] * self.VECTOR_SIZE


# Global instance
ltm = LongTermMemory()


__all__ = ["LongTermMemory", "ltm"]
