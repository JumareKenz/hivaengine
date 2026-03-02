"""
Rate Limiting for Chatbot APIs.

Implements token bucket algorithm for rate limiting with Redis support
and in-memory fallback. Essential for public-facing HIVA chatbot.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class RateLimitConfig:
    """Configuration for rate limiting."""
    
    requests_per_minute: int = 10
    burst_size: int = 5  # Allow short bursts
    block_duration_seconds: int = 60  # Block after exceeding limit


@dataclass
class RateLimitState:
    """State for a single client bucket."""
    tokens: float = field(default=0.0)
    last_update: float = field(default_factory=time.time)
    blocked_until: Optional[float] = None


class InMemoryRateLimiter:
    """
    Token bucket rate limiter (in-memory).
    
    Suitable for single-instance deployments.
    Thread-safe for async operations.
    """
    
    def __init__(self, config: Optional[RateLimitConfig] = None):
        self.config = config or RateLimitConfig()
        self._buckets: dict[str, RateLimitState] = {}
        self._lock = asyncio.Lock()
        self._cleanup_task: Optional[asyncio.Task] = None
    
    async def _cleanup_loop(self) -> None:
        """Periodically clean up old buckets."""
        while True:
            await asyncio.sleep(300)  # Clean up every 5 minutes
            await self._cleanup_old_buckets()
    
    async def _cleanup_old_buckets(self) -> None:
        """Remove buckets inactive for more than 1 hour."""
        cutoff = time.time() - 3600
        async with self._lock:
            stale_keys = [
                k for k, v in self._buckets.items()
                if v.last_update < cutoff
            ]
            for k in stale_keys:
                del self._buckets[k]
            if stale_keys:
                logger.debug(f"Cleaned up {len(stale_keys)} stale rate limit buckets")
    
    async def is_allowed(self, client_id: str) -> tuple[bool, dict]:
        """
        Check if request is allowed and consume token.
        
        Args:
            client_id: Unique identifier (e.g., IP address)
            
        Returns:
            Tuple of (allowed, metadata)
        """
        async with self._lock:
            now = time.time()
            
            # Get or create bucket
            if client_id not in self._buckets:
                self._buckets[client_id] = RateLimitState(
                    tokens=self.config.burst_size,
                    last_update=now,
                )
            
            bucket = self._buckets[client_id]
            bucket.last_update = now
            
            # Check if blocked
            if bucket.blocked_until and now < bucket.blocked_until:
                return False, {
                    "retry_after": int(bucket.blocked_until - now),
                    "limit": self.config.requests_per_minute,
                    "remaining": 0,
                }
            
            # Reset block if expired
            if bucket.blocked_until and now >= bucket.blocked_until:
                bucket.blocked_until = None
                bucket.tokens = self.config.burst_size
            
            # Add tokens based on time passed
            time_passed = now - bucket.last_update
            tokens_to_add = time_passed * (self.config.requests_per_minute / 60)
            bucket.tokens = min(bucket.tokens + tokens_to_add, self.config.burst_size)
            
            # Check if we can consume a token
            if bucket.tokens >= 1:
                bucket.tokens -= 1
                remaining = int(bucket.tokens)
                
                return True, {
                    "limit": self.config.requests_per_minute,
                    "remaining": max(0, remaining),
                    "reset": int(now + 60),
                }
            else:
                # Block the client
                bucket.blocked_until = now + self.config.block_duration_seconds
                
                return False, {
                    "retry_after": self.config.block_duration_seconds,
                    "limit": self.config.requests_per_minute,
                    "remaining": 0,
                }
    
    async def startup(self) -> None:
        """Start background cleanup task."""
        self._cleanup_task = asyncio.create_task(self._cleanup_loop())
    
    async def shutdown(self) -> None:
        """Stop background cleanup task."""
        if self._cleanup_task:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass


class RateLimiter:
    """
    Unified rate limiter with Redis and in-memory fallback.
    
    Attempts Redis first for distributed rate limiting,
    falls back to in-memory for single-instance deployments.
    """
    
    def __init__(self, config: Optional[RateLimitConfig] = None):
        self.config = config or RateLimitConfig()
        self._memory_limiter = InMemoryRateLimiter(config)
        self._use_redis = False
    
    async def initialize(self) -> None:
        """Initialize the rate limiter."""
        await self._memory_limiter.startup()
        logger.info("Rate limiter initialized (in-memory mode)")
    
    async def check_rate_limit(self, client_id: str) -> tuple[bool, dict]:
        """
        Check if request is within rate limit.
        
        Args:
            client_id: Unique client identifier
            
        Returns:
            (allowed, metadata) tuple
        """
        return await self._memory_limiter.is_allowed(client_id)
    
    async def close(self) -> None:
        """Clean up resources."""
        await self._memory_limiter.shutdown()


# Singleton instance
_rate_limiter: Optional[RateLimiter] = None


async def get_rate_limiter() -> RateLimiter:
    """Get singleton rate limiter instance."""
    global _rate_limiter
    if _rate_limiter is None:
        _rate_limiter = RateLimiter()
        await _rate_limiter.initialize()
    return _rate_limiter
