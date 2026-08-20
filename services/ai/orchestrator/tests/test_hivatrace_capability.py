"""
Real HTTP exercise of the HivaTrace capability against a local server standing in for
chatbot_platform's `POST /api/v1/vetting/claim` — real requests over a real socket, not mocked
transport, mirroring tests/test_reporting_connector.py's pattern.

The fake server reproduces the upstream route's *documented contract* (its X-API-Key auth and its
400/401/404/422/429 status codes), so the error-translation logic is tested against the statuses
chatbot_platform actually returns rather than against ones invented here.
"""

import asyncio
import threading

import pytest
import uvicorn
from fastapi import FastAPI, Header, HTTPException

from app.fabric.hivatrace import HivaTraceCapability, VetClaimInput
from app.tools.internal.chatbot_platform_client import ChatbotPlatformClient
from shared.fabric.contracts import (
    CapabilityContext,
    CapabilityRequest,
    CapabilityUnavailable,
    HealthStatus,
    InvalidCapabilityInput,
    PermissionDenied,
    Stability,
)
from shared.fabric.ports import ResolvedSecret

VALID_KEY = "org-platform-key"

UPSTREAM_RESPONSE = {
    "claim_id": "CLM-001",
    "org_id": "org-123",
    "vetting_status": "QUERY",
    "checks": [
        {
            "check_name": "price_comparison",
            "status": "FAIL",
            "reason": "Unit price 4500 exceeds approved tariff 3000 by 50%.",
            "remark_text": "Price above approved tariff",
        }
    ],
    "claim_summary": {
        "claim_id": "CLM-001",
        "facility": "General Hospital",
        "total_submitted_amount": 45000.0,
        "total_recommended_amount": 30000.0,
        "service_line_count": 1,
        "service_lines": [],
    },
    "ai_recommendation": {
        "narrative": "The submitted unit price materially exceeds the approved tariff.",
        "overall_recommendation": "QUERY",
        "confidence": "HIGH",
        "key_concerns": ["price variance"],
        "generated_by": "rule-based fallback",
    },
    "metadata": {
        "vetting_id": "vet-abc-123",
        "timestamp": "2026-07-31T00:00:00Z",
        "duration_ms": 210,
        "checks_run": ["price_comparison"],
    },
}


@pytest.fixture(scope="module")
def fake_chatbot_platform():
    app = FastAPI()

    @app.post("/api/v1/vetting/claim")
    async def vet_claim(body: dict, x_api_key: str = Header(None)):
        if x_api_key != VALID_KEY:
            raise HTTPException(status_code=401, detail="Invalid API key")

        claim_id = body.get("claim_id")
        # Each sentinel maps to a status the real route documents returning.
        if claim_id == "MISSING":
            raise HTTPException(status_code=404, detail="Claim not found")
        if claim_id == "DB-DOWN":
            raise HTTPException(status_code=422, detail="Database connection unavailable")
        if claim_id == "RATE-LIMITED":
            raise HTTPException(status_code=429, detail="Rate limit exceeded")
        if claim_id == "BAD-REQUEST":
            raise HTTPException(status_code=400, detail="Malformed claim_id")
        if claim_id == "TEAPOT":
            raise HTTPException(status_code=418, detail="unexpected")

        return {**UPSTREAM_RESPONSE, "claim_id": claim_id, "_echo": body}

    @app.get("/api/v1/vetting/health")
    async def vetting_health():
        return {"status": "healthy"}

    config = uvicorn.Config(app, host="127.0.0.1", port=8974, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    async def wait_ready():
        for _ in range(100):
            if server.started:
                return
            await asyncio.sleep(0.02)
        raise RuntimeError("fake chatbot_platform server did not start")

    asyncio.run(wait_ready())
    yield "http://127.0.0.1:8974"
    server.should_exit = True
    thread.join(timeout=5)


class _FakeSecretResolver:
    """Stands in for the encrypted per-tenant credential store."""

    def __init__(self, secret: str | None = VALID_KEY) -> None:
        self._secret = secret
        self.calls: list[tuple[str, str]] = []

    async def resolve(self, tenant_id: str, key: str) -> ResolvedSecret:
        self.calls.append((tenant_id, key))
        return ResolvedSecret(secret=self._secret)


def _capability(base_url: str, secret: str | None = VALID_KEY) -> HivaTraceCapability:
    return HivaTraceCapability(
        secrets=_FakeSecretResolver(secret), client=ChatbotPlatformClient(base_url=base_url)
    )


@pytest.fixture
def ctx() -> CapabilityContext:
    return CapabilityContext(tenant_id="org-123", user_id="u1", roles=["org_admin"])


class TestDescriptor:
    def test_declares_itself_read_only_and_ungated(self):
        """Reaching an external service is not the same as changing something — `mutating` tracks
        effect, not egress, and the upstream route performs read-only analysis."""
        permissions = HivaTraceCapability.descriptor.permissions

        assert permissions.mutating is False
        assert permissions.requires_approval is False
        assert permissions.required_roles == ["org_admin"]

    def test_owner_names_the_service_that_actually_owns_the_logic(self):
        """The vetting engine belongs to chatbot_platform; this is a wrapper, and the catalogue
        should not imply the orchestrator owns it."""
        assert HivaTraceCapability.descriptor.owner == "chatbot-platform"
        assert HivaTraceCapability.descriptor.stability is Stability.BETA

    def test_publishes_a_narrower_contract_than_the_upstream_response(self):
        """Deliberate: this is a versioned public contract, so it commits to the fields callers can
        rely on and passes the rest through as `raw`, rather than mirroring another service's large
        nested schema and having to keep it in sync."""
        schema = HivaTraceCapability.descriptor.output_schema

        assert "vetting_status" in schema["properties"]
        assert "raw" in schema["properties"]


class TestSuccessPath:
    @pytest.mark.asyncio
    async def test_vets_a_claim_over_real_http(self, fake_chatbot_platform, ctx):
        capability = _capability(fake_chatbot_platform)

        result = await capability.execute(CapabilityRequest(payload={"claim_id": "CLM-001"}), ctx)

        assert result.success is True
        assert result.output["vetting_status"] == "QUERY"
        assert result.output["checks"][0]["check_name"] == "price_comparison"
        assert result.output["vetting_id"] == "vet-abc-123"
        assert result.capability == "claimify.vet_claim"

    @pytest.mark.asyncio
    async def test_full_upstream_response_is_preserved_under_raw(self, fake_chatbot_platform, ctx):
        """Nothing the upstream returned is lost just because the declared contract is narrower."""
        result = await _capability(fake_chatbot_platform).execute(
            CapabilityRequest(payload={"claim_id": "CLM-001"}), ctx
        )

        assert result.output["raw"]["claim_summary"]["facility"] == "General Hospital"
        assert result.output["raw"]["metadata"]["duration_ms"] == 210

    @pytest.mark.asyncio
    async def test_options_reach_the_upstream_route(self, fake_chatbot_platform, ctx):
        result = await _capability(fake_chatbot_platform).execute(
            CapabilityRequest(
                payload={
                    "claim_id": "CLM-002",
                    "include_ai_recommendation": False,
                    "checks": ["price_comparison"],
                }
            ),
            ctx,
        )
        echoed = result.output["raw"]["_echo"]

        assert echoed["options"]["include_ai_recommendation"] is False
        assert echoed["options"]["checks"] == ["price_comparison"]

    @pytest.mark.asyncio
    async def test_connection_id_falls_back_to_the_context(self, fake_chatbot_platform):
        """A caller who didn't name a connection should still act against the one their context is
        scoped to, rather than silently hitting the org default."""
        ctx = CapabilityContext(tenant_id="org-123", connection_id="conn-from-context")

        result = await _capability(fake_chatbot_platform).execute(
            CapabilityRequest(payload={"claim_id": "CLM-003"}), ctx
        )

        assert result.output["raw"]["_echo"]["connection_id"] == "conn-from-context"

    @pytest.mark.asyncio
    async def test_credential_is_resolved_per_tenant_under_the_claimify_key(self, fake_chatbot_platform, ctx):
        secrets = _FakeSecretResolver()
        capability = HivaTraceCapability(secrets=secrets, client=ChatbotPlatformClient(base_url=fake_chatbot_platform))

        await capability.execute(CapabilityRequest(payload={"claim_id": "CLM-001"}), ctx)

        assert secrets.calls == [("org-123", "claimify")]

    @pytest.mark.asyncio
    async def test_execution_time_is_reported(self, fake_chatbot_platform, ctx):
        result = await _capability(fake_chatbot_platform).execute(
            CapabilityRequest(payload={"claim_id": "CLM-001"}), ctx
        )

        assert result.execution_ms is not None and result.execution_ms >= 0


class TestErrorTranslation:
    """Each case maps a status the upstream route documents onto the fabric's error vocabulary, so
    callers get an actionable failure instead of a generic 502 wrapping someone else's status."""

    @pytest.mark.asyncio
    async def test_unknown_claim_is_invalid_input_not_an_outage(self, fake_chatbot_platform, ctx):
        with pytest.raises(InvalidCapabilityInput) as exc:
            await _capability(fake_chatbot_platform).execute(
                CapabilityRequest(payload={"claim_id": "MISSING"}), ctx
            )

        assert exc.value.status_code == 422
        assert exc.value.details["claim_id"] == "MISSING"

    @pytest.mark.asyncio
    async def test_upstream_422_is_treated_as_unavailable_despite_being_4xx(self, fake_chatbot_platform, ctx):
        """The upstream returns 422 for "claim database unreachable", which is an availability
        problem worth retrying — unlike a 400, which never will be."""
        with pytest.raises(CapabilityUnavailable):
            await _capability(fake_chatbot_platform).execute(
                CapabilityRequest(payload={"claim_id": "DB-DOWN"}), ctx
            )

    @pytest.mark.asyncio
    async def test_bad_request_is_not_retryable(self, fake_chatbot_platform, ctx):
        with pytest.raises(InvalidCapabilityInput):
            await _capability(fake_chatbot_platform).execute(
                CapabilityRequest(payload={"claim_id": "BAD-REQUEST"}), ctx
            )

    @pytest.mark.asyncio
    async def test_rejected_credential_is_permission_denied(self, fake_chatbot_platform, ctx):
        with pytest.raises(PermissionDenied, match="rejected by chatbot_platform"):
            await _capability(fake_chatbot_platform, secret="wrong-key").execute(
                CapabilityRequest(payload={"claim_id": "CLM-001"}), ctx
            )

    @pytest.mark.asyncio
    async def test_rate_limiting_is_reported_as_unavailable(self, fake_chatbot_platform, ctx):
        with pytest.raises(CapabilityUnavailable, match="rate-limited"):
            await _capability(fake_chatbot_platform).execute(
                CapabilityRequest(payload={"claim_id": "RATE-LIMITED"}), ctx
            )

    @pytest.mark.asyncio
    async def test_unexpected_status_degrades_safely(self, fake_chatbot_platform, ctx):
        with pytest.raises(CapabilityUnavailable, match="unexpected status 418"):
            await _capability(fake_chatbot_platform).execute(
                CapabilityRequest(payload={"claim_id": "TEAPOT"}), ctx
            )

    @pytest.mark.asyncio
    async def test_missing_credential_is_403_and_names_the_fix(self, ctx):
        """A configuration gap for one tenant is not an outage, and no retry fixes it."""
        capability = HivaTraceCapability(
            secrets=_FakeSecretResolver(secret=None), client=ChatbotPlatformClient(base_url="http://127.0.0.1:1")
        )

        with pytest.raises(PermissionDenied, match="POST /api/v2/connections"):
            await capability.execute(CapabilityRequest(payload={"claim_id": "CLM-001"}), ctx)

    @pytest.mark.asyncio
    async def test_unreachable_upstream_is_unavailable(self, ctx):
        capability = HivaTraceCapability(
            secrets=_FakeSecretResolver(), client=ChatbotPlatformClient(base_url="http://127.0.0.1:1")
        )

        with pytest.raises(CapabilityUnavailable, match="could not be reached"):
            await capability.execute(CapabilityRequest(payload={"claim_id": "CLM-001"}), ctx)


class TestInputValidation:
    def test_claim_id_is_required_and_non_empty(self):
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            VetClaimInput.model_validate({"claim_id": ""})

    def test_ai_recommendation_defaults_to_on(self):
        assert VetClaimInput.model_validate({"claim_id": "x"}).include_ai_recommendation is True


class TestHealth:
    @pytest.mark.asyncio
    async def test_health_genuinely_probes_the_upstream(self, fake_chatbot_platform, monkeypatch):
        """Unlike the connector capabilities, this one can really check its upstream, because the
        vetting health route needs no tenant credential."""
        from app.core.config import settings

        monkeypatch.setattr(settings, "CHATBOT_PLATFORM_BASE_URL", fake_chatbot_platform)

        health = await _capability(fake_chatbot_platform).health()

        assert health.status is HealthStatus.HEALTHY
        assert health.upstream == {"chatbot_platform": "healthy"}

    @pytest.mark.asyncio
    async def test_unreachable_upstream_reports_unhealthy_not_unknown(self, monkeypatch):
        from app.core.config import settings

        monkeypatch.setattr(settings, "CHATBOT_PLATFORM_BASE_URL", "http://127.0.0.1:1")

        health = await _capability("http://127.0.0.1:1").health()

        assert health.status is HealthStatus.UNHEALTHY
        assert health.upstream == {"chatbot_platform": "unreachable"}


class TestCatalogueRegistration:
    def test_claimify_is_registered_in_the_orchestrator_catalogue(self):
        from app.fabric.registry import build_capability_registry

        registry = build_capability_registry()

        assert "claimify.vet_claim" in registry.names()
        assert registry.describe("claimify.vet_claim").category == "verification"
