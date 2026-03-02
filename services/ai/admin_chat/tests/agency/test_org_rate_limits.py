"""
Tests for per-organization rate limiting with tier-based defaults.

Covers:
- get_org_rate_limits() with Redis cache, DB lookup, tier defaults
- Tier-based defaults (free/standard/enterprise)
- Cache TTL and invalidation
- Fallback when Redis/DB unavailable
"""

import pytest
import json
from unittest.mock import AsyncMock, MagicMock, patch

from app.core.rate_limiter import (
    get_org_rate_limits,
    _tier_defaults,
    _ORG_CONFIG_KEY_PREFIX,
    _ORG_CONFIG_CACHE_TTL,
)


class TestTierDefaults:
    """Tests for tier-based default rate limit mapping."""

    def test_free_tier_defaults(self):
        """Free tier should have lowest limits: 30 chat, 10 insights."""
        chat, insight = _tier_defaults("free", default_chat=60, default_insight=20)
        assert chat == 30
        assert insight == 10

    def test_standard_tier_defaults(self):
        """Standard tier should use global defaults."""
        chat, insight = _tier_defaults("standard", default_chat=60, default_insight=20)
        assert chat == 60
        assert insight == 20

    def test_standard_tier_respects_passed_defaults(self):
        """Standard tier should respect custom defaults passed."""
        chat, insight = _tier_defaults("standard", default_chat=100, default_insight=50)
        assert chat == 100
        assert insight == 50

    def test_enterprise_tier_defaults_from_settings(self):
        """Enterprise tier should use settings/env values."""
        from app.core.config import settings
        original_chat = getattr(settings, "ENTERPRISE_CHAT_RATE_LIMIT", None)
        original_insight = getattr(settings, "ENTERPRISE_INSIGHT_RATE_LIMIT", None)
        try:
            settings.ENTERPRISE_CHAT_RATE_LIMIT = 500
            settings.ENTERPRISE_INSIGHT_RATE_LIMIT = 200
            chat, insight = _tier_defaults("enterprise", default_chat=60, default_insight=20)
            assert chat == 500
            assert insight == 200
        finally:
            if original_chat is not None:
                settings.ENTERPRISE_CHAT_RATE_LIMIT = original_chat
            else:
                delattr(settings, "ENTERPRISE_CHAT_RATE_LIMIT")
            if original_insight is not None:
                settings.ENTERPRISE_INSIGHT_RATE_LIMIT = original_insight
            else:
                delattr(settings, "ENTERPRISE_INSIGHT_RATE_LIMIT")

    def test_enterprise_tier_uses_actual_defaults(self):
        """Enterprise tier should use actual settings defaults (500/200)."""
        from app.core.config import settings
        # The settings have defaults of 500 and 200
        chat, insight = _tier_defaults("enterprise", default_chat=60, default_insight=20)
        assert chat == 500
        assert insight == 200

    def test_tier_case_insensitive(self):
        """Tier matching should be case-insensitive."""
        from app.core.config import settings
        original_chat = getattr(settings, "ENTERPRISE_CHAT_RATE_LIMIT", None)
        original_insight = getattr(settings, "ENTERPRISE_INSIGHT_RATE_LIMIT", None)
        try:
            settings.ENTERPRISE_CHAT_RATE_LIMIT = 500
            settings.ENTERPRISE_INSIGHT_RATE_LIMIT = 200
            
            chat_lower, insight_lower = _tier_defaults("enterprise", 60, 20)
            chat_upper, insight_upper = _tier_defaults("ENTERPRISE", 60, 20)
            chat_mixed, insight_mixed = _tier_defaults("Enterprise", 60, 20)
            
            assert chat_lower == chat_upper == chat_mixed == 500
        finally:
            if original_chat is not None:
                settings.ENTERPRISE_CHAT_RATE_LIMIT = original_chat
            else:
                delattr(settings, "ENTERPRISE_CHAT_RATE_LIMIT")
            if original_insight is not None:
                settings.ENTERPRISE_INSIGHT_RATE_LIMIT = original_insight
            else:
                delattr(settings, "ENTERPRISE_INSIGHT_RATE_LIMIT")

    def test_unknown_tier_fallback(self):
        """Unknown tier should fall back to defaults."""
        chat, insight = _tier_defaults("unknown_tier", default_chat=60, default_insight=20)
        assert chat == 60
        assert insight == 20


class TestGetOrgRateLimits:
    """Tests for org rate limit lookup with caching."""

    @pytest.mark.asyncio
    async def test_cache_hit_returns_cached_values(self):
        """Redis cache hit should return cached limits immediately."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=json.dumps({"chat": 100, "insight": 50}))
        
        chat, insight = await get_org_rate_limits(
            org_id="test-org",
            platform_pool=None,
            redis_client=mock_redis,
            default_chat=60,
            default_insight=20,
        )
        
        assert chat == 100
        assert insight == 50
        mock_redis.get.assert_called_once_with(f"{_ORG_CONFIG_KEY_PREFIX}test-org")

    @pytest.mark.asyncio
    async def test_cache_miss_falls_back_to_db(self):
        """Cache miss should query platform DB."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        mock_redis.setex = AsyncMock()
        
        mock_pool = MagicMock()
        mock_repo = MagicMock()
        mock_repo.get_org_config = AsyncMock(return_value={
            "chat_rate_limit_per_hour": 150,
            "insight_rate_limit_per_hour": 75,
        })
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            chat, insight = await get_org_rate_limits(
                org_id="test-org",
                platform_pool=mock_pool,
                redis_client=mock_redis,
                default_chat=60,
                default_insight=20,
            )
        
        assert chat == 150
        assert insight == 75
        mock_repo.get_org_config.assert_called_once_with("test-org")

    @pytest.mark.asyncio
    async def test_explicit_limits_take_priority_over_tier(self):
        """Explicit per-org columns should override tier defaults."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        mock_redis.setex = AsyncMock()
        
        mock_repo = MagicMock()
        mock_repo.get_org_config = AsyncMock(return_value={
            "tier": "free",  # Would normally give 30/10
            "chat_rate_limit_per_hour": 200,  # But explicit overrides
            "insight_rate_limit_per_hour": 100,
        })
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            chat, insight = await get_org_rate_limits(
                org_id="test-org",
                platform_pool=MagicMock(),
                redis_client=mock_redis,
                default_chat=60,
                default_insight=20,
            )
        
        # Explicit values should win
        assert chat == 200
        assert insight == 100

    @pytest.mark.asyncio
    async def test_tier_used_when_no_explicit_limits(self):
        """Tier defaults used when no explicit per-org limits set."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        mock_redis.setex = AsyncMock()
        
        mock_repo = MagicMock()
        mock_repo.get_org_config = AsyncMock(return_value={
            "tier": "enterprise",
        })
        
        from app.core.config import settings
        original_chat = getattr(settings, "ENTERPRISE_CHAT_RATE_LIMIT", None)
        original_insight = getattr(settings, "ENTERPRISE_INSIGHT_RATE_LIMIT", None)
        try:
            settings.ENTERPRISE_CHAT_RATE_LIMIT = 500
            settings.ENTERPRISE_INSIGHT_RATE_LIMIT = 200
            
            with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
                chat, insight = await get_org_rate_limits(
                    org_id="test-org",
                    platform_pool=MagicMock(),
                    redis_client=mock_redis,
                    default_chat=60,
                    default_insight=20,
                )
            
            assert chat == 500
            assert insight == 200
        finally:
            if original_chat is not None:
                settings.ENTERPRISE_CHAT_RATE_LIMIT = original_chat
            else:
                delattr(settings, "ENTERPRISE_CHAT_RATE_LIMIT")
            if original_insight is not None:
                settings.ENTERPRISE_INSIGHT_RATE_LIMIT = original_insight
            else:
                delattr(settings, "ENTERPRISE_INSIGHT_RATE_LIMIT")

    @pytest.mark.asyncio
    async def test_partial_explicit_limits(self):
        """Explicit chat limit overrides tier, insight uses global default."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        mock_redis.setex = AsyncMock()
        
        mock_repo = MagicMock()
        mock_repo.get_org_config = AsyncMock(return_value={
            "tier": "enterprise",
            "chat_rate_limit_per_hour": 300,  # Override chat only
            # No insight_rate_limit_per_hour - uses global default (not tier)
        })
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            chat, insight = await get_org_rate_limits(
                org_id="test-org",
                platform_pool=MagicMock(),
                redis_client=mock_redis,
                default_chat=60,
                default_insight=20,
            )
        
        # Chat uses explicit value (300), insight uses global default (20)
        # Note: tier defaults are only used when NO explicit limits are set
        assert chat == 300
        assert insight == 20

    @pytest.mark.asyncio
    async def test_explicit_insight_with_tier(self):
        """Explicit insight limit with tier for chat."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        mock_redis.setex = AsyncMock()
        
        mock_repo = MagicMock()
        mock_repo.get_org_config = AsyncMock(return_value={
            "tier": "enterprise",
            "insight_rate_limit_per_hour": 150,  # Override insight only
        })
        
        from app.core.config import settings
        try:
            settings.ENTERPRISE_CHAT_RATE_LIMIT = 500
            settings.ENTERPRISE_INSIGHT_RATE_LIMIT = 200
            
            with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
                chat, insight = await get_org_rate_limits(
                    org_id="test-org",
                    platform_pool=MagicMock(),
                    redis_client=mock_redis,
                    default_chat=60,
                    default_insight=20,
                )
            
            # Chat uses tier default (500), insight uses explicit (150)
            assert chat == 500
            assert insight == 150
        finally:
            pass  # Settings will be reset by other tests if needed

    @pytest.mark.asyncio
    async def test_db_error_uses_defaults(self):
        """DB error should gracefully fall back to defaults."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        
        mock_pool = MagicMock()
        mock_repo = MagicMock()
        mock_repo.get_org_config = AsyncMock(side_effect=Exception("DB connection lost"))
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            chat, insight = await get_org_rate_limits(
                org_id="test-org",
                platform_pool=mock_pool,
                redis_client=mock_redis,
                default_chat=60,
                default_insight=20,
            )
        
        # Should use defaults on error
        assert chat == 60
        assert insight == 20

    @pytest.mark.asyncio
    async def test_redis_error_uses_db(self):
        """Redis error should continue to DB lookup."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(side_effect=Exception("Redis connection lost"))
        
        mock_repo = MagicMock()
        mock_repo.get_org_config = AsyncMock(return_value={
            "chat_rate_limit_per_hour": 100,
            "insight_rate_limit_per_hour": 50,
        })
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            chat, insight = await get_org_rate_limits(
                org_id="test-org",
                platform_pool=MagicMock(),
                redis_client=mock_redis,
                default_chat=60,
                default_insight=20,
            )
        
        # Should still get DB values
        assert chat == 100
        assert insight == 50

    @pytest.mark.asyncio
    async def test_no_redis_uses_db(self):
        """None redis_client should skip cache and use DB."""
        mock_repo = MagicMock()
        mock_repo.get_org_config = AsyncMock(return_value={
            "chat_rate_limit_per_hour": 120,
            "insight_rate_limit_per_hour": 60,
        })
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            chat, insight = await get_org_rate_limits(
                org_id="test-org",
                platform_pool=MagicMock(),
                redis_client=None,
                default_chat=60,
                default_insight=20,
            )
        
        assert chat == 120
        assert insight == 60

    @pytest.mark.asyncio
    async def test_no_platform_pool_uses_defaults(self):
        """None platform_pool should use defaults."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        
        chat, insight = await get_org_rate_limits(
            org_id="test-org",
            platform_pool=None,
            redis_client=mock_redis,
            default_chat=60,
            default_insight=20,
        )
        
        assert chat == 60
        assert insight == 20

    @pytest.mark.asyncio
    async def test_result_cached_in_redis(self):
        """DB lookup result should be cached in Redis."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        mock_redis.setex = AsyncMock()
        
        mock_repo = MagicMock()
        mock_repo.get_org_config = AsyncMock(return_value={
            "chat_rate_limit_per_hour": 150,
            "insight_rate_limit_per_hour": 75,
        })
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            await get_org_rate_limits(
                org_id="test-org",
                platform_pool=MagicMock(),
                redis_client=mock_redis,
                default_chat=60,
                default_insight=20,
            )
        
        # Verify cache write
        mock_redis.setex.assert_called_once()
        call_args = mock_redis.setex.call_args
        assert call_args[0][0] == f"{_ORG_CONFIG_KEY_PREFIX}test-org"  # key
        assert call_args[0][1] == _ORG_CONFIG_CACHE_TTL  # TTL
        # Verify cached value is JSON with correct structure
        cached_data = json.loads(call_args[0][2])
        assert cached_data["chat"] == 150
        assert cached_data["insight"] == 75

    @pytest.mark.asyncio
    async def test_org_not_found_uses_defaults(self):
        """Org not in DB should use defaults."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        
        mock_repo = MagicMock()
        mock_repo.get_org_config = AsyncMock(return_value=None)  # No org found
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            chat, insight = await get_org_rate_limits(
                org_id="unknown-org",
                platform_pool=MagicMock(),
                redis_client=mock_redis,
                default_chat=60,
                default_insight=20,
            )
        
        assert chat == 60
        assert insight == 20

    @pytest.mark.asyncio
    async def test_cache_write_error_ignored(self):
        """Cache write errors should not fail the request."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        mock_redis.setex = AsyncMock(side_effect=Exception("Redis write failed"))
        
        mock_repo = MagicMock()
        mock_repo.get_org_config = AsyncMock(return_value={
            "chat_rate_limit_per_hour": 100,
            "insight_rate_limit_per_hour": 50,
        })
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            # Should not raise
            chat, insight = await get_org_rate_limits(
                org_id="test-org",
                platform_pool=MagicMock(),
                redis_client=mock_redis,
                default_chat=60,
                default_insight=20,
            )
        
        # Should still return correct values
        assert chat == 100
        assert insight == 50


class TestRateLimiterIntegration:
    """Integration-style tests for the rate limiter."""

    @pytest.mark.asyncio
    async def test_full_flow_cache_population(self):
        """Full flow: cache miss → DB lookup → cache write."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)  # Cache miss
        mock_redis.setex = AsyncMock()
        
        mock_repo = MagicMock()
        mock_repo.get_org_config = AsyncMock(return_value={
            "tier": "standard",
            "chat_rate_limit_per_hour": 100,
            "insight_rate_limit_per_hour": 50,
        })
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            # First call - cache miss
            chat1, insight1 = await get_org_rate_limits(
                org_id="test-org",
                platform_pool=MagicMock(),
                redis_client=mock_redis,
                default_chat=60,
                default_insight=20,
            )
            
            # Simulate cache hit on second call
            mock_redis.get = AsyncMock(return_value=json.dumps({"chat": 100, "insight": 50}))
            
            chat2, insight2 = await get_org_rate_limits(
                org_id="test-org",
                platform_pool=MagicMock(),
                redis_client=mock_redis,
                default_chat=60,
                default_insight=20,
            )
        
        assert chat1 == chat2 == 100
        assert insight1 == insight2 == 50
        # DB should only be hit once
        assert mock_repo.get_org_config.call_count == 1

    @pytest.mark.asyncio
    async def test_different_orgs_different_caches(self):
        """Each org should have its own cache key."""
        mock_redis = AsyncMock()
        mock_redis.get = AsyncMock(return_value=None)
        mock_redis.setex = AsyncMock()
        
        mock_repo = MagicMock()
        mock_repo.get_org_config = AsyncMock(side_effect=[
            {"chat_rate_limit_per_hour": 100, "insight_rate_limit_per_hour": 50},
            {"chat_rate_limit_per_hour": 200, "insight_rate_limit_per_hour": 100},
        ])
        
        with patch("app.repositories.org_connection_repo.OrgConnectionRepository", return_value=mock_repo):
            chat1, insight1 = await get_org_rate_limits(
                org_id="org-1",
                platform_pool=MagicMock(),
                redis_client=mock_redis,
                default_chat=60,
                default_insight=20,
            )
            chat2, insight2 = await get_org_rate_limits(
                org_id="org-2",
                platform_pool=MagicMock(),
                redis_client=mock_redis,
                default_chat=60,
                default_insight=20,
            )
        
        assert chat1 == 100
        assert chat2 == 200
        # Verify different cache keys used
        cache_keys = [call[0][0] for call in mock_redis.get.call_args_list]
        assert f"{_ORG_CONFIG_KEY_PREFIX}org-1" in cache_keys
        assert f"{_ORG_CONFIG_KEY_PREFIX}org-2" in cache_keys
