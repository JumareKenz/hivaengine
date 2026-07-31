"""Context-layer tests.

The concurrency test is the important one: the entire justification for using `contextvars` instead
of a module-level global is that two simultaneous requests for different tenants must not see each
other's context. Asserting that with actual concurrent tasks — rather than sequentially — is the only
way that claim is really tested.
"""

import asyncio

import httpx
import pytest

from shared.fabric.context import (
    ContextNotBound,
    CorrelationIdMiddleware,
    bind_context,
    bind_correlation_id,
    correlation_id_from_headers,
    current_context,
    current_correlation_id,
    current_tenant_id,
    require_context,
)
from shared.fabric.contracts import CapabilityContext


class TestBinding:
    def test_nothing_is_bound_by_default(self):
        assert current_context() is None
        assert current_correlation_id() is None
        assert current_tenant_id() is None

    def test_bind_makes_context_ambient_then_restores(self, ctx):
        with bind_context(ctx):
            assert current_context() is ctx
            assert current_tenant_id() == "tenant-1"

        assert current_context() is None

    def test_binding_also_binds_the_correlation_id(self, ctx):
        """If the id in the logs and the id in the audit row could disagree, an incident becomes
        unreconstructable — so they're bound together, never separately."""
        with bind_context(ctx):
            assert current_correlation_id() == ctx.correlation_id

    def test_nesting_restores_the_outer_context_not_none(self):
        """Token-based reset rather than setting None: an inner scope must not erase an outer one."""
        outer = CapabilityContext(tenant_id="outer")
        inner = CapabilityContext(tenant_id="inner")

        with bind_context(outer):
            with bind_context(inner):
                assert current_tenant_id() == "inner"
            assert current_tenant_id() == "outer"

    def test_context_is_restored_even_when_the_block_raises(self, ctx):
        with pytest.raises(ValueError):
            with bind_context(ctx):
                raise ValueError("boom")

        assert current_context() is None

    def test_correlation_id_can_be_bound_before_a_tenant_is_known(self):
        """The pre-authentication window: an ASGI middleware adopts an inbound id before auth has
        verified anything, so an id can legitimately exist with no tenant yet."""
        with bind_correlation_id("inbound-123"):
            assert current_correlation_id() == "inbound-123"
            assert current_context() is None


class TestRequireAccessors:
    def test_require_raises_a_named_error_when_unbound(self):
        """An audit adapter must not write a row with no tenant — misattributed evidence is worse
        than none."""
        with pytest.raises(ContextNotBound, match="bind_context"):
            require_context()

    def test_require_returns_the_context_when_bound(self, ctx):
        with bind_context(ctx):
            assert require_context() is ctx

    def test_current_never_raises_so_a_log_filter_is_safe(self):
        """Log filters run on every line including error paths; one that raised would be a
        catastrophic amplifier."""
        assert current_context() is None  # no exception


class TestConcurrentIsolation:
    @pytest.mark.asyncio
    async def test_concurrent_tasks_do_not_see_each_others_tenant(self):
        """The whole reason for contextvars over a global. Each task binds its own tenant, yields
        control mid-scope (forcing genuine interleaving), then re-reads what it sees."""
        observed: dict[str, list[str]] = {}

        async def handle(tenant: str) -> None:
            ctx = CapabilityContext(tenant_id=tenant)
            with bind_context(ctx):
                seen = [current_tenant_id()]
                await asyncio.sleep(0)  # let the other tasks run inside their own scopes
                seen.append(current_tenant_id())
                await asyncio.sleep(0)
                seen.append(current_tenant_id())
                observed[tenant] = seen

        await asyncio.gather(*(handle(f"tenant-{i}") for i in range(8)))

        assert all(seen == [tenant] * 3 for tenant, seen in observed.items())

    @pytest.mark.asyncio
    async def test_a_child_task_inherits_the_context_it_was_created_under(self):
        """asyncio copies the context at task creation, which is what makes a capability's own
        internal `create_task` calls stay correctly attributed."""
        with bind_context(CapabilityContext(tenant_id="parent-tenant")):
            assert await asyncio.create_task(_read_tenant()) == "parent-tenant"


async def _read_tenant() -> str | None:
    return current_tenant_id()


class TestCorrelationIdExtraction:
    def test_explicit_correlation_header_wins(self):
        headers = [(b"x-correlation-id", b"abc"), (b"x-request-id", b"def")]

        assert correlation_id_from_headers(headers) == "abc"

    def test_falls_back_to_request_id(self):
        assert correlation_id_from_headers([(b"x-request-id", b"def")]) == "def"

    def test_adopts_the_trace_id_from_a_w3c_traceparent(self):
        """So HIVA joins a trace that started upstream instead of starting a second, disconnected
        one."""
        traceparent = b"00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"

        assert correlation_id_from_headers([(b"traceparent", traceparent)]) == "4bf92f3577b34da6a3ce929d0e0e4736"

    @pytest.mark.parametrize(
        "traceparent",
        [b"garbage", b"00-tooshort-00f067aa0ba902b7-01", b"00-" + b"0" * 32 + b"-00f067aa0ba902b7-01"],
    )
    def test_malformed_traceparent_costs_a_correlation_id_not_a_request(self, traceparent):
        """Including the all-zero trace id, which the W3C spec defines as invalid."""
        assert correlation_id_from_headers([(b"traceparent", traceparent)]) is None

    def test_header_matching_is_case_insensitive(self):
        assert correlation_id_from_headers([(b"X-Correlation-ID", b"abc")]) == "abc"

    def test_absent_headers_yield_none(self):
        assert correlation_id_from_headers([]) is None


class TestCorrelationIdMiddleware:
    """Driven through a real ASGI request cycle with httpx, not by calling the middleware directly —
    the point is that it works as mounted middleware, including the response-header path."""

    @staticmethod
    def _app(scope, receive, send):
        async def inner(scope, receive, send):
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain")],
            })
            await send({"type": "http.response.body", "body": (current_correlation_id() or "").encode()})

        return inner(scope, receive, send)

    @pytest.fixture
    def client(self):
        app = CorrelationIdMiddleware(self._app)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    @pytest.mark.asyncio
    async def test_inbound_correlation_id_is_bound_and_echoed(self, client):
        async with client:
            response = await client.get("/", headers={"X-Correlation-ID": "from-caller"})

        assert response.text == "from-caller"
        assert response.headers["x-correlation-id"] == "from-caller"

    @pytest.mark.asyncio
    async def test_one_is_generated_when_the_caller_sends_none(self, client):
        async with client:
            response = await client.get("/")

        assert response.text
        assert response.headers["x-correlation-id"] == response.text

    @pytest.mark.asyncio
    async def test_the_middleware_never_binds_a_tenant_from_a_header(self, client):
        """Tenancy comes from a verified credential. A middleware trusting a header for the most
        security-relevant field in the system would be the whole ballgame."""
        async with client:
            await client.get("/", headers={"X-Tenant-Id": "attacker-supplied"})

        assert current_context() is None

    @pytest.mark.asyncio
    async def test_scope_does_not_leak_after_the_response(self, client):
        async with client:
            await client.get("/", headers={"X-Correlation-ID": "transient"})

        assert current_correlation_id() is None
