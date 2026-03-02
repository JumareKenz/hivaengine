"""
Vector-Based User Profile Service.

Stores and retrieves user preferences using vector embeddings:
- Language preference (English, Hausa, Yoruba, Igbo, Pidgin)
- Detail level preference (brief, standard, detailed)
- Query patterns and common topics
- Accessibility needs

Privacy:
- Uses same user_hash as long_term_memory (irreversible)
- No PII stored
- Embeddings enable similarity-based user grouping
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, asdict
from typing import Optional, List, Dict, Any
from datetime import datetime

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
from app.services.long_term_memory import LongTermMemory

logger = logging.getLogger(__name__)


@dataclass
class UserProfile:
    """User preferences (no PII)."""
    language_preference: str = "english"
    detail_level: str = "standard"
    query_patterns: List[str] = None
    common_topics: List[str] = None
    accessibility_needs: List[str] = None
    last_updated: str = None
    
    def __post_init__(self):
        if self.query_patterns is None:
            self.query_patterns = []
        if self.common_topics is None:
            self.common_topics = []
        if self.accessibility_needs is None:
            self.accessibility_needs = []
        if self.last_updated is None:
            self.last_updated = datetime.utcnow().isoformat()
    
    def to_embedding_text(self) -> str:
        """Convert profile to text for embedding."""
        parts = [
            f"lang:{self.language_preference}",
            f"detail:{self.detail_level}",
            f"patterns:{','.join(self.query_patterns[:5])}",
            f"topics:{','.join(self.common_topics[:5])}",
        ]
        return " | ".join(parts)
    
    def to_prompt_context(self) -> str:
        """Convert profile to prompt injection text."""
        context_parts = []
        
        # Language instruction
        lang_map = {
            "hausa": "Respond in Hausa language.",
            "yoruba": "Respond in Yoruba language.",
            "igbo": "Respond in Igbo language.",
            "pidgin": "Respond in Nigerian Pidgin English.",
            "english": ""
        }
        lang_instruction = lang_map.get(self.language_preference.lower(), "")
        if lang_instruction:
            context_parts.append(lang_instruction)
        
        # Detail level
        detail_map = {
            "brief": "Keep responses concise (2-3 sentences).",
            "detailed": "Provide comprehensive explanations with examples.",
            "standard": ""
        }
        detail_instruction = detail_map.get(self.detail_level.lower(), "")
        if detail_instruction:
            context_parts.append(detail_instruction)
        
        # Accessibility
        if "large_text" in self.accessibility_needs:
            context_parts.append("Use clear formatting with appropriate spacing.")
        if "simple_language" in self.accessibility_needs:
            context_parts.append("Use simple, easy-to-understand language.")
        
        return "\n".join(context_parts)


class UserProfileManager:
    """Manages vector-based user profiles in Qdrant."""
    
    COLLECTION_NAME = "user_profiles"
    VECTOR_SIZE = 384
    
    # Profile change threshold - re-embed if similarity below this
    PROFILE_DRIFT_THRESHOLD = 0.7
    
    def __init__(self):
        self.client = QdrantClient(
            host=settings.QDRANT_HOST,
            port=settings.QDRANT_PORT
        )
        self.ltm = LongTermMemory()  # For user_hash generation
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
                logger.info(f"Created profile collection: {self.COLLECTION_NAME}")
        except Exception as e:
            logger.error(f"Failed to ensure collection: {e}")
            raise
    
    async def get_profile(self, user_id: str) -> UserProfile:
        """
        Retrieve existing profile or create default.
        
        Args:
            user_id: Original user identifier
            
        Returns:
            UserProfile (existing or default)
        """
        try:
            user_hash = self.ltm._generate_user_hash(user_id)
            if not user_hash:
                return UserProfile()
            
            result = self.client.retrieve(
                collection_name=self.COLLECTION_NAME,
                ids=[user_hash],
                with_payload=True
            )
            
            if result and len(result) > 0:
                payload = result[0].payload
                return UserProfile(
                    language_preference=payload.get("language_preference", "english"),
                    detail_level=payload.get("detail_level", "standard"),
                    query_patterns=payload.get("query_patterns", []),
                    common_topics=payload.get("common_topics", []),
                    accessibility_needs=payload.get("accessibility_needs", []),
                    last_updated=payload.get("last_updated", datetime.utcnow().isoformat())
                )
            
            return UserProfile()
            
        except Exception as e:
            logger.error(f"Failed to get profile: {e}")
            return UserProfile()
    
    async def update_profile(
        self,
        user_id: str,
        profile: UserProfile,
        force_reembed: bool = False
    ) -> bool:
        """
        Store or update user profile.
        
        Args:
            user_id: Original user identifier
            profile: Profile to store
            force_reembed: Force re-embedding even if similar
            
        Returns:
            True if successful
        """
        try:
            user_hash = self.ltm._generate_user_hash(user_id)
            if not user_hash:
                return False
            
            # Check if we should re-embed (profile drift detection)
            should_reembed = force_reembed
            if not force_reembed:
                existing = await self.get_profile(user_id)
                if existing.last_updated:
                    similarity = self._calculate_similarity(existing, profile)
                    should_reembed = similarity < self.PROFILE_DRIFT_THRESHOLD
            
            # Update timestamp
            profile.last_updated = datetime.utcnow().isoformat()
            
            # Generate embedding
            if should_reembed:
                embedding = await self._embed_profile(profile)
            else:
                # Keep existing embedding if similar
                existing_point = self.client.retrieve(
                    collection_name=self.COLLECTION_NAME,
                    ids=[user_hash]
                )
                embedding = existing_point[0].vector if existing_point else await self._embed_profile(profile)
            
            # Store
            payload = asdict(profile)
            
            self.client.upsert(
                collection_name=self.COLLECTION_NAME,
                points=[PointStruct(
                    id=user_hash,
                    vector=embedding,
                    payload=payload
                )]
            )
            
            logger.debug(f"Updated profile for user_hash {user_hash[:8]}...")
            return True
            
        except Exception as e:
            logger.error(f"Failed to update profile: {e}")
            return False
    
    async def update_from_interaction(
        self,
        user_id: str,
        query: str,
        detected_language: Optional[str] = None,
        detected_detail_pref: Optional[str] = None
    ):
        """
        Update profile based on interaction patterns.
        
        Args:
            user_id: User identifier
            query: User's query
            detected_language: Language detected in query
            detected_detail_pref: Detail level preference detected
        """
        try:
            profile = await self.get_profile(user_id)
            
            # Update language if detected and different
            if detected_language and detected_language != profile.language_preference:
                # Only update if high confidence (multiple detections)
                profile.language_preference = detected_language
            
            # Update detail preference
            if detected_detail_pref:
                profile.detail_level = detected_detail_pref
            
            # Extract topics from query (simple keyword extraction)
            query_lower = query.lower()
            topic_keywords = {
                "enrollment": ["enroll", "register", "sign up", "join"],
                "claims": ["claim", "reimbursement", "payment"],
                "benefits": ["benefit", "coverage", "what is covered"],
                "providers": ["hospital", "doctor", "clinic", "provider"],
            }
            
            for topic, keywords in topic_keywords.items():
                if any(kw in query_lower for kw in keywords):
                    if topic not in profile.common_topics:
                        profile.common_topics.append(topic)
                        profile.common_topics = profile.common_topics[-10:]  # Keep last 10
            
            # Update query patterns
            if "how" in query_lower:
                if "how_to" not in profile.query_patterns:
                    profile.query_patterns.append("how_to")
            if "what" in query_lower:
                if "what_is" not in profile.query_patterns:
                    profile.query_patterns.append("what_is")
            
            profile.query_patterns = profile.query_patterns[-5:]  # Keep last 5
            
            await self.update_profile(user_id, profile)
            
        except Exception as e:
            logger.error(f"Failed to update profile from interaction: {e}")
    
    async def find_similar_users(self, user_id: str, limit: int = 5) -> List[str]:
        """
        Find users with similar profiles for collaborative insights.
        
        Args:
            user_id: User to find similar users for
            limit: Max number of similar users
            
        Returns:
            List of user_hashes (anonymized)
        """
        try:
            user_hash = self.ltm._generate_user_hash(user_id)
            if not user_hash:
                return []
            
            # Get user's embedding
            user_point = self.client.retrieve(
                collection_name=self.COLLECTION_NAME,
                ids=[user_hash]
            )
            
            if not user_point:
                return []
            
            # Search for similar profiles
            results = self.client.search(
                collection_name=self.COLLECTION_NAME,
                query_vector=user_point[0].vector,
                limit=limit + 1  # +1 to exclude self
            )
            
            similar = [r.id for r in results if r.id != user_hash][:limit]
            return similar
            
        except Exception as e:
            logger.error(f"Failed to find similar users: {e}")
            return []
    
    def _calculate_similarity(self, p1: UserProfile, p2: UserProfile) -> float:
        """Calculate simple similarity between profiles (0-1)."""
        score = 0.0
        count = 0
        
        if p1.language_preference == p2.language_preference:
            score += 1.0
        count += 1
        
        if p1.detail_level == p2.detail_level:
            score += 1.0
        count += 1
        
        # Jaccard similarity for topics
        if p1.common_topics and p2.common_topics:
            set1 = set(p1.common_topics)
            set2 = set(p2.common_topics)
            intersection = len(set1 & set2)
            union = len(set1 | set2)
            if union > 0:
                score += intersection / union
            count += 1
        
        return score / count if count > 0 else 0.0
    
    async def _embed_profile(self, profile: UserProfile) -> List[float]:
        """Generate embedding for profile."""
        try:
            from sentence_transformers import SentenceTransformer
            
            if not hasattr(self, '_embedding_model'):
                self._embedding_model = SentenceTransformer(settings.EMBEDDING_MODEL)
            
            text = profile.to_embedding_text()
            embedding = self._embedding_model.encode(text, convert_to_numpy=True)
            return embedding.tolist()
            
        except Exception as e:
            logger.error(f"Profile embedding failed: {e}")
            return [0.0] * self.VECTOR_SIZE


# Global instance
profile_manager = UserProfileManager()


__all__ = ["UserProfile", "UserProfileManager", "profile_manager"]
