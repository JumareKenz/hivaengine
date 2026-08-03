"""Canned upstream responses and fakes shared by the capability tests.

The canned vet response is shaped exactly like chatbot_platform's `VetClaimResponse` — field
names and remark codes verified against the check sources (see findings.py's module docstring).
If upstream renames a field, the E2E verification catches it; these fixtures pin the mapping
logic itself.
"""

from typing import Any

from shared.fabric.ports import ResolvedSecret

from hiva_claims_intelligence.upstream import UpstreamStatusError, VettingUpstream


def price_check(
    status: str,
    remark_code: str,
    *,
    line_id: int = 1,
    submitted: float = 1500.0,
    approved: float = 1000.0,
    quantity: float = 1.0,
    variance: float | None = 50.0,
) -> dict[str, Any]:
    return {
        "check_name": "price_comparison",
        "status": status,
        "reason": f"synthetic price finding {remark_code}",
        "remark_text": f"Line {line_id}",
        "remark_code": remark_code,
        "submitted_value": submitted,
        "recommended_value": approved,
        "variance": variance,
        "details": {
            "line_id": line_id,
            "service_code": 42,
            "service_name": "Test service",
            "quantity": quantity,
            "line_total_submitted": submitted * quantity,
            "line_total_approved": approved * quantity,
        },
    }


def simple_check(check_name: str, status: str, remark_code: str, **details: Any) -> dict[str, Any]:
    return {
        "check_name": check_name,
        "status": status,
        "reason": f"synthetic {check_name} finding {remark_code}",
        "remark_text": remark_code,
        "remark_code": remark_code,
        "submitted_value": None,
        "recommended_value": None,
        "variance": None,
        "details": details or {"line_id": 1},
    }


def vet_response(checks: list[dict[str, Any]], *, status: str = "QUERY") -> dict[str, Any]:
    total_submitted = sum(
        c["details"].get("line_total_submitted", 0.0) for c in checks if c.get("details")
    )
    total_approved = sum(
        c["details"].get("line_total_approved", 0.0) for c in checks if c.get("details")
    )
    return {
        "claim_id": "CLM-TEST-1",
        "org_id": "11111111-1111-1111-1111-111111111111",
        "vetting_status": status,
        "checks": checks,
        "claim_summary": {
            "claim_id": "CLM-TEST-1",
            "enrollee_id": "ENR-1",
            "facility": "Test Facility",
            "total_submitted_amount": total_submitted,
            "total_recommended_amount": total_approved,
            "service_line_count": len(checks),
            "service_lines": [],
        },
        "ai_recommendation": None,
        "metadata": {
            "vetting_id": "d2f7e6a4-0000-0000-0000-000000000000",
            "timestamp": "2026-07-31T00:00:00+00:00",
            "duration_ms": 12,
            "checks_run": sorted({"price", "dosage", "eligibility", "drug_flags"}),
        },
    }


def list_claims_response(*, claims: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    claims = claims if claims is not None else [
        {"claim_id": "CLM-TEST-1", "created_at": "2026-07-31T09:40:00+00:00", "status": None, "total_amount": 45000.0},
        {"claim_id": "CLM-TEST-2", "created_at": "2026-07-30T08:10:00+00:00", "status": "submitted", "total_amount": 12000.0},
    ]
    return {"claims": claims, "count": len(claims)}


class FakeUpstream(VettingUpstream):
    """Returns a canned response and records what it was asked, or raises a configured error."""

    def __init__(self, response: dict[str, Any] | None = None, error: Exception | None = None):
        super().__init__("http://fake-upstream:0")
        self._response = response
        self._error = error
        self.calls: list[dict[str, Any]] = []

    async def vet_claim(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response

    async def list_claims(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response

    async def probe_health(self) -> tuple[bool, str]:
        return True, "fake upstream"


class FakeSecrets:
    def __init__(self, secret: str | None = "org-api-key"):
        self._secret = secret
        self.requests: list[tuple[str, str]] = []

    async def resolve(self, tenant_id: str, key: str) -> ResolvedSecret:
        self.requests.append((tenant_id, key))
        return ResolvedSecret(secret=self._secret)


def status_error(code: int) -> UpstreamStatusError:
    return UpstreamStatusError(code, "synthetic upstream error body")
