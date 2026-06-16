"""
Test fixtures for vetting service tests.
"""

import pytest
from decimal import Decimal
from typing import Dict, List


@pytest.fixture
def mock_claim() -> Dict:
    """Mock claim header data."""
    return {
        "claim_id": "CLM-2026-12345",
        "enrollee_id": "ENR-789",
        "claim_date": "2026-06-15",
        "service_date": "2026-06-15",
        "total_amount": Decimal("45000"),
        "status": "submitted",
        "facility_code": "FAC-001",
        "facility_name": "General Hospital",
        "provider_id": "PROV-123",
    }


@pytest.fixture
def mock_service_lines() -> List[Dict]:
    """Mock service line items."""
    return [
        {
            "line_id": 1,
            "claim_id": "CLM-2026-12345",
            "service_code": "SVC-001",
            "drug_code": None,
            "quantity": Decimal("1"),
            "unit_price": Decimal("15000"),
            "days_supply": None,
            "dosage": None,
            "frequency": None,
            "line_total": Decimal("15000"),
        },
        {
            "line_id": 2,
            "claim_id": "CLM-2026-12345",
            "service_code": None,
            "drug_code": "DRG-456",
            "quantity": Decimal("30"),
            "unit_price": Decimal("1000"),
            "days_supply": 30,
            "dosage": "500mg",
            "frequency": "BID",
            "line_total": Decimal("30000"),
        },
    ]


@pytest.fixture
def mock_enrollee() -> Dict:
    """Mock enrollee data."""
    return {
        "enrollee_id": "ENR-789",
        "member_id": "ENR-789",
        "plan_id": "PLAN-GOLD",
        "status": "active",
        "enrollment_date": "2025-01-01",
        "termination_date": None,
        "is_dependant": False,
        "relationship": "SELF",
        "dependant_status": None,
    }


@pytest.fixture
def mock_plan() -> Dict:
    """Mock benefit plan data."""
    return {
        "plan_id": "PLAN-GOLD",
        "plan_name": "Gold Plus",
        "benefit_package": "Comprehensive",
        "coverage_rules": {},
        "covered_services": [],
    }


@pytest.fixture
def mock_tariffs() -> Dict[str, Dict]:
    """Mock tariff data."""
    return {
        "SVC-001": {
            "service_code": "SVC-001",
            "approved_price": Decimal("12000"),
            "effective_date": "2026-01-01",
            "expiry_date": None,
        },
    }


@pytest.fixture
def mock_drugs() -> Dict[str, Dict]:
    """Mock drug catalog data."""
    return {
        "DRG-456": {
            "drug_code": "DRG-456",
            "drug_name": "Generic Antibiotic",
            "is_generic": True,
            "requires_prior_auth": False,
            "requires_authorization": False,
            "restrictions": None,
            "restriction_reason": None,
            "drug_class": "Antibiotics",
            "therapeutic_class": "Anti-infectives",
            "generic_available": None,
            "generic_alternative": None,
            "max_daily_dose": None,
        },
    }


@pytest.fixture
def mock_bedrock_response() -> Dict:
    """Mock Bedrock API response."""
    return {
        "output": {
            "message": {
                "content": [
                    {
                        "text": '{"narrative": "Price variance detected on 1 service line. Enrollee eligibility confirmed.", "overall_recommendation": "QUERY", "confidence": "MEDIUM", "key_concerns": ["Price exceeds tariff by 25%"]}'
                    }
                ]
            }
        }
    }
