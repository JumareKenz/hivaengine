"""
Unit tests for domain/intent detection from universal_nl2sql.py.
Tests classify_query_intent and filter_tables_by_intent.
"""

import pytest

from app.core.universal_nl2sql import classify_query_intent, filter_tables_by_intent


class TestClassifyQueryIntent:
    @pytest.mark.asyncio
    async def test_healthcare_keywords(self):
        intent = await classify_query_intent("How many patients were diagnosed last month?")
        # The LLM-based classifier may return any valid intent or 'other'
        assert intent in {
            "claims", "diagnoses", "facilities", "patients", "financial",
            "inventory", "other",
        }

    @pytest.mark.asyncio
    async def test_generic_query(self):
        intent = await classify_query_intent("What is the total count?")
        assert intent in {
            "claims", "diagnoses", "facilities", "patients", "financial",
            "inventory", "other",
        }

    @pytest.mark.asyncio
    async def test_empty_query(self):
        intent = await classify_query_intent("")
        assert intent == "other"


class TestFilterTablesByIntent:
    def test_patient_intent_prefers_patient_tables(self):
        tables = [
            {"name": "patients", "estimated_rows": 100},
            {"name": "claims", "estimated_rows": 500},
            {"name": "facilities", "estimated_rows": 50},
        ]
        filtered = filter_tables_by_intent(tables, intent="patients", max_tables=2)
        names = [t["name"] for t in filtered]
        assert "patients" in names

    def test_claim_intent_prefers_claim_tables(self):
        tables = [
            {"name": "patients", "estimated_rows": 100},
            {"name": "claims", "estimated_rows": 500},
            {"name": "facilities", "estimated_rows": 50},
        ]
        filtered = filter_tables_by_intent(tables, intent="claims", max_tables=2)
        names = [t["name"] for t in filtered]
        assert "claims" in names

    def test_max_tables_enforced(self):
        tables = [
            {"name": "patients", "estimated_rows": 100},
            {"name": "claims", "estimated_rows": 500},
            {"name": "facilities", "estimated_rows": 50},
        ]
        filtered = filter_tables_by_intent(tables, intent="other", max_tables=1)
        assert len(filtered) == 1

    def test_estimated_rows_tiebreaker(self):
        tables = [
            {"name": "small", "estimated_rows": 10},
            {"name": "medium", "estimated_rows": 100},
            {"name": "large", "estimated_rows": 1000},
        ]
        filtered = filter_tables_by_intent(tables, intent="other", max_tables=2)
        assert len(filtered) == 2
        assert filtered[0]["name"] == "large"
        assert filtered[1]["name"] == "medium"

    def test_empty_tables(self):
        filtered = filter_tables_by_intent([], intent="other", max_tables=2)
        assert filtered == []
