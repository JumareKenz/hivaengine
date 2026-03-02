# Implementation Plan: 4-Domain Production Systems for HIVA

## Overview
4 domains: JWT Secret Management, Telegram Alerts, Multi-Key Groq with Redis Caching, Morning Briefing Automation.

## New Files (22 files)

### Domain 1: JWT Secret Management (3 files)
1. **`admin_chat/app/core/secret_manager.py`** - Secret generation, validation, rotation
   - `SecretManager` class: generate 256-bit secrets, validate strength, rotation tracking
   - Dual-key acceptance during rotation window (old key valid 24h)
   - Startup validation: reject <32 char secrets, predictable patterns
   - Key ID tracking (hash of first 4 bytes) for audit without exposing secret

2. **`admin_chat/app/core/jwt_provider.py`** - JWT token lifecycle
   - `JWTProvider` class: issue, validate, refresh tokens
   - HS256 only (reject none, RS256 without key infra)
   - Constant-time comparison for signature verification
   - Token claims: sub, state_code, iat, exp, jti (unique ID)
   - Configurable expiry (default 1h access, 24h refresh)

3. **`tests/security/test_jwt_management.py`** - JWT security tests
   - Secret generation strength tests
   - Rotation zero-downtime test
   - Algorithm restriction tests
   - Token expiry enforcement
   - Key ID audit trail verification

### Domain 2: Telegram Alert Integration (5 files)
4. **`admin_chat/app/services/telegram_bot.py`** - Telegram Bot API client
   - `TelegramBot` class: async HTTP client (aiohttp, no new dependency)
   - `send_message()`, `send_alert()`, `edit_message()`, `send_callback_buttons()`
   - Retry with exponential backoff (max 3 attempts)
   - Message queue for offline delivery when API down
   - Rate limiting: max 10 alerts/minute per state
   - Markdown formatting with 4000-char truncation

5. **`admin_chat/app/core/alert_manager.py`** - Severity classification & routing
   - `AlertManager` class: P1-P4 severity classification
   - Escalation chain: P1 → DM + group + escalation timer; P2 → DM + group; P3 → group; P4 → daily digest
   - Per-state Telegram group routing
   - Deduplication: same alert ID updates existing message
   - Quiet hours: P3-P4 queue 10PM-6AM WAT
   - Acknowledgment tracking with Redis (or in-memory fallback)
   - Auto-escalation timer (5min primary, 10min secondary)

6. **`admin_chat/app/core/alert_templates.py`** - Message formatting
   - Structured alert templates: severity icon, state, timestamp, description, runbook link
   - Inline keyboard buttons: [Acknowledge] [Escalate] [Resolve] [Details]
   - Daily digest formatter
   - Morning briefing formatter (reused by Domain 4)

7. **`admin_chat/app/api/telegram_webhook.py`** - Webhook endpoint for callbacks
   - `POST /api/v2/telegram/webhook` - receive button callbacks
   - Acknowledge, escalate, resolve handlers
   - Signature verification for Telegram updates

8. **`tests/alerts/test_telegram.py`** - Alert system tests
   - Message formatting tests
   - Severity routing tests
   - Escalation timer tests
   - Rate limiting tests
   - Deduplication tests
   - Queue persistence tests

### Domain 3: Multi-Key Groq with Redis Caching (5 files)
9. **`admin_chat/app/services/redis_client.py`** - Redis connection manager
   - `RedisClient` class: async Redis wrapper (using raw aiohttp or socket)
   - Lightweight RESP protocol client (avoid redis-py dependency weight)
   - Actually: use `redis[hiredis]` package for production reliability
   - Connection pooling, auto-reconnect
   - Graceful degradation: if Redis down, return cache miss (never fail)
   - Health check method for readiness probe

10. **`admin_chat/app/core/cache_manager.py`** - Intelligent caching layer
    - `CacheManager` class: query hash → cached result
    - Key format: `hiva:{state}:{query_hash}:{time_bucket}`
    - TTL strategy: real-time 5min, recent 30min, historical 4h, static 24h
    - Cache stampede protection: distributed lock (SET NX EX)
    - Cache warmup: pre-populate top 20 queries per state
    - Metrics: hit/miss/error counters

11. **`admin_chat/app/core/budget_manager.py`** - Per-state cost tracking
    - `BudgetManager` class: track Groq API spend per state
    - Redis-backed counters: `hiva:budget:{state}:{month}`
    - Soft limit (80%) → warning alert
    - Hard limit (100%) → cache-only mode
    - Emergency override (audit logged)
    - Cost visibility: hourly, daily, monthly breakdowns
    - Predictive: "budget exhausted in N days at current rate"
    - Rollover: unused budget transfers (up to 50% cap)

12. **`admin_chat/app/core/groq_key_manager.py`** - Per-state API key management
    - `GroqKeyManager` class: maps state_code → API key
    - Key storage: env vars `GROQ_KEY_{STATE}` or single shared key fallback
    - Key rotation support (quarterly)
    - Isolation: per-state httpx/aiohttp sessions
    - Usage tracking per key

13. **`tests/cache/test_redis_cache.py`** - Cache & budget tests
    - Cache hit/miss tests (mocked Redis)
    - TTL strategy verification
    - Stampede protection tests
    - Budget enforcement tests
    - Key isolation tests
    - Redis failure graceful degradation

### Domain 4: Morning Briefing Automation (4 files)
14. **`admin_chat/app/services/briefing_engine.py`** - Data collection & insight generation
    - `BriefingEngine` class: parallel data collection (5 queries per state)
    - Queries: claims summary, anomalies, provider activity, enrollee trends, top issues
    - Anomaly detection using existing `analytics_engine.py`
    - Narrative construction with state context using existing `intelligence.py`
    - Headline generation: "one number that matters"
    - Action items: prioritized with estimated impact

15. **`admin_chat/app/services/briefing_scheduler.py`** - Scheduling & delivery
    - `BriefingScheduler` class: asyncio-based scheduler
    - Fixed: 08:00 WAT (UTC+1) daily
    - Early warning: 07:00 if overnight incident detected
    - No Sunday briefings (unless critical anomaly)
    - Delivery via TelegramBot to state groups
    - Retry on delivery failure
    - Engagement tracking: delivery confirmation

16. **`admin_chat/app/api/briefing_routes.py`** - Briefing management API
    - `GET /api/v2/briefings/preview/{state_code}` - preview today's briefing
    - `POST /api/v2/briefings/trigger/{state_code}` - manually trigger briefing
    - `GET /api/v2/briefings/history/{state_code}` - past briefings
    - `POST /api/v2/briefings/settings` - opt-out, timing preferences

17. **`tests/briefing/test_briefing.py`** - Briefing tests
    - Content generation accuracy
    - Scheduling correctness (timezone handling)
    - Delivery pipeline tests
    - Anomaly detection integration
    - State personalization tests

### Cross-cutting (5 files)
18. **`admin_chat/app/core/rate_limiter.py`** - Token bucket rate limiter
    - Per-state, per-endpoint rate limiting
    - Redis-backed (in-memory fallback)
    - Configurable: requests/minute per state

19. **`admin_chat/app/core/cost_tracker.py`** - Groq API cost calculation
    - Token counting (approximate)
    - Per-model pricing table
    - Cost aggregation by state, time period

20. **`tests/integration/test_full_pipeline.py`** - End-to-end integration
    - JWT → cache check → budget check → Groq → cache store → alert on anomaly
    - Full pipeline with mocked externals

## Modified Files (5 files)

21. **`admin_chat/app/core/config.py`** - Add new settings
    - Redis: `REDIS_URL`, `REDIS_PASSWORD`, `REDIS_DB`
    - Telegram: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, state group chat IDs
    - Budget: `GROQ_MONTHLY_BUDGET_PER_STATE`, `GROQ_BUDGET_SOFT_LIMIT_PCT`
    - Briefing: `BRIEFING_ENABLED`, `BRIEFING_TIME_WAT`, `BRIEFING_TIMEZONE`
    - JWT: `JWT_ROTATION_WINDOW_HOURS`, `JWT_ACCESS_TOKEN_EXPIRE_MINUTES`
    - Per-state Groq keys: `GROQ_KEY_ZAM`, `GROQ_KEY_KAN`, etc.

22. **`admin_chat/main.py`** - Register new components
    - Initialize Redis client in lifespan
    - Initialize Telegram bot
    - Start briefing scheduler
    - Mount webhook and briefing routes
    - Graceful shutdown for all async tasks

23. **`admin_chat/requirements.txt`** - Add dependencies
    - `redis[hiredis]>=5.0.0`
    - `cryptography>=41.0.0` (for secret management)

24. **`admin_chat/app/services/groq_client.py`** - Integrate cache & budget
    - Check cache before API call
    - Check budget before API call
    - Use per-state API key from GroqKeyManager
    - Store result in cache after API call
    - Record cost in budget manager

25. **`admin_chat/app/api/v2/routes.py`** - Add cache & alert integration
    - Cache check at query entry point
    - Trigger alerts on anomalies detected
    - Budget status in response metadata

## Implementation Sequence

### Phase 1: JWT Secret Management (Domain 1)
- secret_manager.py, jwt_provider.py
- Update config.py with JWT settings
- Tests

### Phase 2: Telegram Alert Integration (Domain 2)
- telegram_bot.py, alert_manager.py, alert_templates.py
- telegram_webhook.py
- Update config.py, main.py
- Tests

### Phase 3: Multi-Key Groq + Redis (Domain 3)
- redis_client.py, cache_manager.py, budget_manager.py, groq_key_manager.py
- Update groq_client.py, routes.py, config.py
- rate_limiter.py, cost_tracker.py
- Update requirements.txt
- Tests

### Phase 4: Morning Briefing (Domain 4)
- briefing_engine.py, briefing_scheduler.py, briefing_routes.py
- Update main.py
- Tests

### Phase 5: Integration Testing
- Full pipeline integration test
- Verify all domains work together

## Key Design Decisions

1. **Redis client**: Use `redis[hiredis]` package - production-grade, async support, connection pooling
2. **Telegram**: Use raw aiohttp (already installed) instead of python-telegram-bot - fewer dependencies
3. **Scheduler**: asyncio-based (no Celery) - simpler, sufficient for single-instance
4. **Budget tracking**: Redis counters with monthly key rotation
5. **Cache keys**: SHA256 hash of normalized query + state for deduplication
6. **Rate limiting**: Token bucket algorithm, Redis-backed with in-memory fallback
7. **All new systems gracefully degrade**: Redis down → in-memory fallback; Telegram down → queue; Budget unknown → allow
