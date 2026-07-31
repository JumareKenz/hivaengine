"""
RC1 review (docs/platform/RC1-REVIEW.md §1, finding #2 — blocker): the capability invoke route
had zero rate limiting. This exercises the real enforcement function `invoke_capability` calls
(`_enforce_invoke_rate_limit`) against the real process-wide `_invoke_rate_limiter` singleton —
not a mock — so a passing test here means the actual object the route uses actually trips.
"""

import pytest
from fastapi import HTTPException

from app.api.v2.capabilities import _enforce_invoke_rate_limit, _invoke_rate_limiter
from app.core.graph_state import UserContext


def _user(tenant_id: str) -> UserContext:
    return UserContext(user_id="u1", tenant_id=tenant_id, roles=["org_admin"])


def test_within_burst_is_allowed():
    user = _user("rc1-test-tenant-allowed")
    for _ in range(_invoke_rate_limiter._bucket.burst):
        _enforce_invoke_rate_limit(user, "claims.validate")  # must not raise


def test_exceeding_burst_raises_429_with_typed_shape():
    user = _user("rc1-test-tenant-exceeded")
    burst = _invoke_rate_limiter._bucket.burst
    for _ in range(burst):
        _enforce_invoke_rate_limit(user, "claims.validate")

    with pytest.raises(HTTPException) as exc_info:
        _enforce_invoke_rate_limit(user, "claims.validate")

    assert exc_info.value.status_code == 429
    detail = exc_info.value.detail
    assert detail["code"] == "rate_limited"
    assert "rc1-test-tenant-exceeded" in detail["details"]["key"]


def test_limit_is_scoped_per_tenant_and_per_capability():
    burst = _invoke_rate_limiter._bucket.burst
    exhausted_user = _user("rc1-test-tenant-scoped")
    for _ in range(burst):
        _enforce_invoke_rate_limit(exhausted_user, "claims.validate")
    with pytest.raises(HTTPException):
        _enforce_invoke_rate_limit(exhausted_user, "claims.validate")

    # A different tenant is unaffected by the first tenant's exhausted bucket.
    _enforce_invoke_rate_limit(_user("rc1-test-tenant-scoped-other"), "claims.validate")

    # The SAME tenant calling a DIFFERENT capability is unaffected too — one noisy capability
    # doesn't burn the tenant's whole budget for every other one.
    _enforce_invoke_rate_limit(exhausted_user, "reporting.render")
