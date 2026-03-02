"""
Shared Knowledge Base Clients for HIVA Chatbots.

Provides interfaces to external health knowledge sources:
- Health.gov API
- MedlinePlus API (NIH/NLM)
- WHO Global Health Observatory
- Semantic Scholar for health research

These are used by the HIVA public chatbot to provide evidence-based answers.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class KnowledgeSource(BaseModel):
    """A piece of knowledge from an external source."""
    
    title: str = Field(description="Title of the knowledge piece")
    content: str = Field(description="Content/answer")
    source: str = Field(description="Source name (e.g., 'MedlinePlus')")
    url: Optional[str] = Field(default=None, description="Source URL")
    confidence: float = Field(default=0.8, ge=0.0, le=1.0, description="Source reliability")
    last_updated: Optional[str] = Field(default=None, description="Last update timestamp")


class HealthKnowledgeResponse(BaseModel):
    """Response from knowledge base query."""
    
    query: str = Field(description="Original query")
    results: list[KnowledgeSource] = Field(default_factory=list)
    total_sources: int = Field(default=0)
    has_reliable_info: bool = Field(default=False)
    processing_time_ms: float = Field(default=0.0)


class BaseKnowledgeClient(ABC):
    """Abstract base class for knowledge clients."""
    
    def __init__(self, cache_ttl: int = 3600):
        self.cache: dict[str, tuple[float, Any]] = {}
        self.cache_ttl = cache_ttl
        self._client: Optional[httpx.AsyncClient] = None
    
    @property
    def client(self) -> httpx.AsyncClient:
        """Get or create HTTP client."""
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=30.0,
                limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
            )
        return self._client
    
    def _get_cache_key(self, query: str) -> str:
        """Generate cache key for query."""
        return hashlib.sha256(query.lower().strip().encode()).hexdigest()[:16]
    
    def _get_cached(self, key: str) -> Optional[Any]:
        """Get cached result if not expired."""
        if key in self.cache:
            timestamp, data = self.cache[key]
            if asyncio.get_event_loop().time() - timestamp < self.cache_ttl:
                return data
            del self.cache[key]
        return None
    
    def _set_cached(self, key: str, data: Any) -> None:
        """Cache result with timestamp."""
        self.cache[key] = (asyncio.get_event_loop().time(), data)
    
    @abstractmethod
    async def search(self, query: str, max_results: int = 5) -> list[KnowledgeSource]:
        """Search the knowledge source."""
        pass
    
    async def close(self) -> None:
        """Close HTTP client."""
        if self._client and not self._client.is_closed:
            await self._client.aclose()


class MedlinePlusClient(BaseKnowledgeClient):
    """
    MedlinePlus API client (NIH/NLM).
    
    MedlinePlus is a reliable source of health information for patients
    and their families, maintained by the U.S. National Library of Medicine.
    """
    
    BASE_URL = "https://wsearch.nlm.nih.gov/ws/query"
    
    async def search(self, query: str, max_results: int = 5) -> list[KnowledgeSource]:
        """Search MedlinePlus for health information."""
        cache_key = self._get_cache_key(f"medline:{query}")
        cached = self._get_cached(cache_key)
        if cached:
            return cached
        
        try:
            params = {
                "db": "healthTopics",
                "term": query,
                "retmax": max_results,
                "rettype": "json",
            }
            
            response = await self.client.get(self.BASE_URL, params=params)
            response.raise_for_status()
            
            data = response.json()
            results = []
            
            for item in data.get("list", {}).get("document", []):
                # Extract content from the item
                content_parts = []
                if isinstance(item.get("content"), list):
                    content_parts = [c.get("#text", "") for c in item["content"]]
                elif isinstance(item.get("content"), dict):
                    content_parts = [item["content"].get("#text", "")]
                
                content = " ".join(filter(None, content_parts))
                if len(content) > 500:
                    content = content[:500] + "..."
                
                source = KnowledgeSource(
                    title=item.get("title", "MedlinePlus Article"),
                    content=content or "Health information from MedlinePlus",
                    source="MedlinePlus (NIH)",
                    url=item.get("url", [None])[0] if isinstance(item.get("url"), list) else item.get("url"),
                    confidence=0.95,  # High confidence for NIH content
                )
                results.append(source)
            
            self._set_cached(cache_key, results)
            return results
            
        except Exception as e:
            logger.warning(f"MedlinePlus search failed: {e}")
            return []


class HealthGovClient(BaseKnowledgeClient):
    """
    Health.gov API client.
    
    Health.gov provides evidence-based health information and resources
    from the U.S. Department of Health and Human Services.
    """
    
    BASE_URL = "https://health.gov/myhealthfinder/api/v3/topicsearch.json"
    
    async def search(self, query: str, max_results: int = 5) -> list[KnowledgeSource]:
        """Search Health.gov for health topics."""
        cache_key = self._get_cache_key(f"healthgov:{query}")
        cached = self._get_cached(cache_key)
        if cached:
            return cached
        
        try:
            params = {
                "keyword": query,
                "lang": "en",
            }
            
            response = await self.client.get(self.BASE_URL, params=params)
            response.raise_for_status()
            
            data = response.json()
            results = []
            
            resources = data.get("Result", {}).get("Resources", {}).get("Resource", [])
            if not isinstance(resources, list):
                resources = [resources]
            
            for item in resources[:max_results]:
                content = item.get("Sections", {}).get("section", [{}])[0].get("Content", "")
                if isinstance(content, list):
                    content = content[0] if content else ""
                
                if len(content) > 500:
                    content = content[:500] + "..."
                
                source = KnowledgeSource(
                    title=item.get("Title", "Health Topic"),
                    content=content or "Health information from Health.gov",
                    source="Health.gov (HHS)",
                    url=item.get("AccessibleVersion", item.get("Url")),
                    confidence=0.92,
                )
                results.append(source)
            
            self._set_cached(cache_key, results)
            return results
            
        except Exception as e:
            logger.warning(f"Health.gov search failed: {e}")
            return []


class WikipediaHealthClient(BaseKnowledgeClient):
    """
    Wikipedia Health Topics client.
    
    Used as a fallback for general health concepts with appropriate
    confidence scoring and disclaimers.
    """
    
    BASE_URL = "https://en.wikipedia.org/api/rest_v1/page/summary"
    SEARCH_URL = "https://en.wikipedia.org/w/api.php"
    
    async def search(self, query: str, max_results: int = 3) -> list[KnowledgeSource]:
        """Search Wikipedia for health-related topics."""
        cache_key = self._get_cache_key(f"wiki:{query}")
        cached = self._get_cached(cache_key)
        if cached:
            return cached
        
        try:
            # First, search for relevant pages
            search_params = {
                "action": "query",
                "list": "search",
                "srsearch": f"{query} health medical",
                "format": "json",
                "srlimit": max_results,
            }
            
            response = await self.client.get(self.SEARCH_URL, params=search_params)
            response.raise_for_status()
            
            data = response.json()
            results = []
            
            for item in data.get("query", {}).get("search", []):
                title = item.get("title", "")
                snippet = item.get("snippet", "").replace("<span class=\"searchmatch\">", "").replace("</span>", "")
                
                # Get the page URL
                page_url = f"https://en.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}"
                
                source = KnowledgeSource(
                    title=title,
                    content=snippet or f"Information about {title}",
                    source="Wikipedia",
                    url=page_url,
                    confidence=0.75,  # Lower confidence for Wikipedia
                )
                results.append(source)
            
            self._set_cached(cache_key, results)
            return results
            
        except Exception as e:
            logger.warning(f"Wikipedia search failed: {e}")
            return []


class AggregatedKnowledgeBase:
    """
    Aggregated knowledge base that queries multiple sources.
    
    Provides redundancy and comprehensive coverage by combining
    results from multiple authoritative health sources.
    """
    
    def __init__(self):
        self.clients: list[BaseKnowledgeClient] = [
            MedlinePlusClient(),
            HealthGovClient(),
            WikipediaHealthClient(),
        ]
        self._fallback_content: dict[str, str] = {
            "general_health": """
                For general health questions, please consult:
                - Your healthcare provider for personal medical advice
                - MedlinePlus (medlineplus.gov) for reliable health information
                - Your local health department for community health resources
            """,
            "emergency": """
                If you are experiencing a medical emergency, call your local emergency number immediately.
                For Nigeria: Call 112 or 767 for emergency services.
            """,
        }
    
    async def query(
        self,
        query: str,
        max_results_per_source: int = 3,
        min_confidence: float = 0.7,
    ) -> HealthKnowledgeResponse:
        """
        Query all knowledge sources and aggregate results.
        
        Args:
            query: User's health question
            max_results_per_source: Max results from each source
            min_confidence: Minimum confidence threshold
            
        Returns:
            Aggregated knowledge response
        """
        import time
        start_time = time.time()
        
        # Query all sources in parallel
        tasks = [
            client.search(query, max_results_per_source)
            for client in self.clients
        ]
        
        results_by_source = await asyncio.gather(*tasks, return_exceptions=True)
        
        # Aggregate and filter results
        all_results: list[KnowledgeSource] = []
        for source_results in results_by_source:
            if isinstance(source_results, Exception):
                continue
            for result in source_results:
                if result.confidence >= min_confidence:
                    all_results.append(result)
        
        # Sort by confidence
        all_results.sort(key=lambda x: x.confidence, reverse=True)
        
        # Limit total results
        all_results = all_results[:10]
        
        processing_time = (time.time() - start_time) * 1000
        
        return HealthKnowledgeResponse(
            query=query,
            results=all_results,
            total_sources=len(all_results),
            has_reliable_info=len(all_results) > 0 and all_results[0].confidence >= 0.9,
            processing_time_ms=processing_time,
        )
    
    async def get_fallback_response(self, query_type: str = "general_health") -> KnowledgeSource:
        """Get fallback response for when no sources are available."""
        content = self._fallback_content.get(query_type, self._fallback_content["general_health"])
        return KnowledgeSource(
            title="General Health Guidance",
            content=content,
            source="HIVA System",
            confidence=0.5,
        )
    
    async def close(self) -> None:
        """Close all client connections."""
        await asyncio.gather(*[client.close() for client in self.clients])


# Singleton instance
_knowledge_base: Optional[AggregatedKnowledgeBase] = None


def get_knowledge_base() -> AggregatedKnowledgeBase:
    """Get singleton knowledge base instance."""
    global _knowledge_base
    if _knowledge_base is None:
        _knowledge_base = AggregatedKnowledgeBase()
    return _knowledge_base
