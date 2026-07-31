"""Real token-bucket behavior, not mocked-away: burst is consumable up front, refill is
time-driven, keys are independent, and the bucket dict stays bounded under many distinct keys.
RC1 review (docs/platform/RC1-REVIEW.md §1, finding #2)."""

import time

import pytest

from shared.middleware.rate_limiting import RateLimitExceeded, RateLimiter, TokenBucket


def test_burst_is_consumable_immediately_then_exhausted():
    bucket = TokenBucket(rate=1.0, burst=3)
    assert bucket.allow("k") is True
    assert bucket.allow("k") is True
    assert bucket.allow("k") is True
    assert bucket.allow("k") is False


def test_tokens_refill_over_real_time():
    bucket = TokenBucket(rate=100.0, burst=1)  # 100/sec => refills a token in ~10ms
    assert bucket.allow("k") is True
    assert bucket.allow("k") is False
    time.sleep(0.03)
    assert bucket.allow("k") is True


def test_keys_are_independent():
    bucket = TokenBucket(rate=1.0, burst=1)
    assert bucket.allow("a") is True
    assert bucket.allow("a") is False
    assert bucket.allow("b") is True  # a fresh key starts with its own full burst


def test_bucket_dict_stays_bounded_under_many_distinct_keys():
    bucket = TokenBucket(rate=1.0, burst=1, max_keys=10)
    for i in range(100):
        bucket.allow(f"key-{i}")
    assert len(bucket._buckets) <= 10


def test_rate_limiter_raises_typed_exception_with_the_offending_key():
    limiter = RateLimiter(requests_per_minute=60.0, burst=1)
    limiter.check("tenant-1:claims.validate")
    with pytest.raises(RateLimitExceeded) as exc_info:
        limiter.check("tenant-1:claims.validate")
    assert exc_info.value.key == "tenant-1:claims.validate"


def test_rate_limiter_keys_are_scoped_independently():
    limiter = RateLimiter(requests_per_minute=60.0, burst=1)
    limiter.check("tenant-1:claims.validate")
    limiter.check("tenant-2:claims.validate")  # different tenant, same capability — not shared
    limiter.check("tenant-1:reporting.render")  # same tenant, different capability — not shared
