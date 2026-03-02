"""
Tests for intent classification and large schema handling in OrgSQLPipeline.

Covers:
- classify_query_intent() with various query types
- filter_tables_by_intent() table filtering
- Intent-to-table keyword matching
- Fallback behavior on classification failure
"""

import pytest
from unittest.mock import AsyncMock, patch

from app.services.org_sql_pipeline import (
    classify_query_intent,
    filter_tables_by_intent,
    _INTENT_KEYWORDS,
    _INTENT_OTHER,
)


class TestClassifyQueryIntent:
    """Tests for the fast Groq-based intent classifier."""

    @pytest.mark.asyncio
    async def test_classify_claims_query(self):
        """Claims-related queries should return 'claims' intent."""
        with patch("app.services.org_sql_pipeline.groq_client.generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = "claims"
            result = await classify_query_intent("How many claims were submitted last month?")
            assert result == "claims"

    @pytest.mark.asyncio
    async def test_classify_diagnoses_query(self):
        """Diagnosis-related queries should return 'diagnoses' intent."""
        with patch("app.services.org_sql_pipeline.groq_client.generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = "diagnoses"
            result = await classify_query_intent("Top 10 diagnosis codes by frequency")
            assert result == "diagnoses"

    @pytest.mark.asyncio
    async def test_classify_facilities_query(self):
        """Facility-related queries should return 'facilities' intent."""
        with patch("app.services.org_sql_pipeline.groq_client.generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = "facilities"
            result = await classify_query_intent("Which facilities have highest approval rates?")
            assert result == "facilities"

    @pytest.mark.asyncio
    async def test_classify_patients_query(self):
        """Patient-related queries should return 'patients' intent."""
        with patch("app.services.org_sql_pipeline.groq_client.generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = "patients"
            result = await classify_query_intent("How many patients enrolled this quarter?")
            assert result == "patients"

    @pytest.mark.asyncio
    async def test_classify_financial_query(self):
        """Financial queries should return 'financial' intent."""
        with patch("app.services.org_sql_pipeline.groq_client.generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = "financial"
            result = await classify_query_intent("Total disbursement amounts by month")
            assert result == "financial"

    @pytest.mark.asyncio
    async def test_classify_inventory_query(self):
        """Inventory/drug queries should return 'inventory' intent."""
        with patch("app.services.org_sql_pipeline.groq_client.generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = "inventory"
            result = await classify_query_intent("Stock levels for essential medicines")
            assert result == "inventory"

    @pytest.mark.asyncio
    async def test_classify_ambiguous_query_defaults_to_other(self):
        """Ambiguous queries should return 'other' as fallback."""
        with patch("app.services.org_sql_pipeline.groq_client.generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = "other"
            result = await classify_query_intent("Show me some data")
            assert result == "other"

    @pytest.mark.asyncio
    async def test_classify_handles_groq_error(self):
        """On Groq error, should gracefully fall back to 'other'."""
        with patch("app.services.org_sql_pipeline.groq_client.generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.side_effect = Exception("Groq API error")
            result = await classify_query_intent("Any query")
            assert result == "other"

    @pytest.mark.asyncio
    async def test_classify_strips_punctuation(self):
        """Classifier should strip punctuation from response."""
        with patch("app.services.org_sql_pipeline.groq_client.generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = "claims."  # Has trailing punctuation
            result = await classify_query_intent("Claims count")
            assert result == "claims"

    @pytest.mark.asyncio
    async def test_classify_invalid_response_defaults_to_other(self):
        """Invalid/unknown intent responses should map to 'other'."""
        with patch("app.services.org_sql_pipeline.groq_client.generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = "unknown_category"
            result = await classify_query_intent("Some query")
            assert result == "other"

    @pytest.mark.asyncio
    async def test_classify_empty_response_defaults_to_other(self):
        """Empty response should map to 'other'."""
        with patch("app.services.org_sql_pipeline.groq_client.generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = ""
            result = await classify_query_intent("Some query")
            assert result == "other"


class TestFilterTablesByIntent:
    """Tests for table filtering based on intent category."""

    def test_filter_claims_intent_prioritizes_claim_tables(self):
        """Claims intent should prioritize tables with 'claim' in name."""
        tables = [
            {"name": "users", "estimated_rows": 1000},
            {"name": "claims", "estimated_rows": 5000},
            {"name": "claims_items", "estimated_rows": 10000},
            {"name": "settings", "estimated_rows": 10},
        ]
        result = filter_tables_by_intent(tables, "claims", max_tables=2)
        assert len(result) == 2
        # Claims-related tables should be first
        assert "claim" in result[0]["name"].lower()

    def test_filter_diagnoses_intent_prioritizes_diagnosis_tables(self):
        """Diagnoses intent should prioritize tables with diagnosis keywords."""
        tables = [
            {"name": "patients", "estimated_rows": 5000},
            {"name": "diagnosis_codes", "estimated_rows": 3000},
            {"name": "icd10_codes", "estimated_rows": 2000},
            {"name": "appointments", "estimated_rows": 8000},
        ]
        result = filter_tables_by_intent(tables, "diagnoses", max_tables=2)
        assert len(result) == 2
        names = [t["name"].lower() for t in result]
        assert any("diagnos" in n or "icd" in n for n in names)

    def test_filter_patient_intent_prioritizes_patient_tables(self):
        """Patients intent should prioritize tables with patient keywords."""
        tables = [
            {"name": "claims", "estimated_rows": 10000},
            {"name": "patient_records", "estimated_rows": 5000},
            {"name": "enrollees", "estimated_rows": 4500},
            {"name": "audit_log", "estimated_rows": 50000},
        ]
        result = filter_tables_by_intent(tables, "patients", max_tables=2)
        names = [t["name"].lower() for t in result]
        assert any("patient" in n or "enrollee" in n for n in names)

    def test_filter_respects_max_tables(self):
        """Should return at most max_tables tables."""
        tables = [{"name": f"table_{i}", "estimated_rows": i * 100} for i in range(20)]
        for max_tables in [5, 10, 12]:
            result = filter_tables_by_intent(tables, "claims", max_tables=max_tables)
            assert len(result) <= max_tables

    def test_filter_other_intent_uses_row_count_only(self):
        """Other intent should sort by row count only (no keyword boost)."""
        tables = [
            {"name": "small_claims", "estimated_rows": 100},
            {"name": "large_users", "estimated_rows": 10000},
            {"name": "medium_items", "estimated_rows": 1000},
        ]
        result = filter_tables_by_intent(tables, "other", max_tables=2)
        # Should be sorted by row count desc
        assert result[0]["estimated_rows"] == 10000
        assert result[1]["estimated_rows"] == 1000

    def test_filter_facilities_intent_prioritizes_facility_tables(self):
        """Facilities intent should prioritize tables with facility keywords."""
        tables = [
            {"name": "claims", "estimated_rows": 10000},
            {"name": "hospitals", "estimated_rows": 500},
            {"name": "clinics", "estimated_rows": 300},
            {"name": "providers", "estimated_rows": 400},
        ]
        result = filter_tables_by_intent(tables, "facilities", max_tables=2)
        names = [t["name"].lower() for t in result]
        assert any("hospital" in n or "clinic" in n or "provider" in n for n in names)

    def test_filter_financial_intent_prioritizes_payment_tables(self):
        """Financial intent should prioritize tables with payment/financial keywords."""
        tables = [
            {"name": "patients", "estimated_rows": 5000},
            {"name": "payments", "estimated_rows": 8000},
            {"name": "disbursements", "estimated_rows": 3000},
            {"name": "fees", "estimated_rows": 2000},
        ]
        result = filter_tables_by_intent(tables, "financial", max_tables=2)
        names = [t["name"].lower() for t in result]
        assert any(kw in " ".join(names) for kw in ["payment", "disburse", "fee"])

    def test_filter_inventory_intent_prioritizes_drug_tables(self):
        """Inventory intent should prioritize tables with drug/medicine keywords."""
        tables = [
            {"name": "patients", "estimated_rows": 5000},
            {"name": "drugs", "estimated_rows": 500},
            {"name": "pharmacy_stock", "estimated_rows": 1000},
            {"name": "medicines", "estimated_rows": 800},
        ]
        result = filter_tables_by_intent(tables, "inventory", max_tables=2)
        names = [t["name"].lower() for t in result]
        assert any(kw in " ".join(names) for kw in ["drug", "pharmacy", "medicine"])

    def test_empty_tables_returns_empty(self):
        """Empty table list should return empty."""
        result = filter_tables_by_intent([], "claims", max_tables=10)
        assert result == []

    def test_keyword_scoring_boosts_matches(self):
        """Tables matching intent keywords should get +2 score boost."""
        tables = [
            {"name": "unrelated", "estimated_rows": 10000},  # High rows but no keyword
            {"name": "claim_submissions", "estimated_rows": 100},  # Low rows but keyword
        ]
        result = filter_tables_by_intent(tables, "claims", max_tables=1)
        # Keyword match should win despite lower row count
        assert result[0]["name"] == "claim_submissions"


class TestIntentKeywordsMapping:
    """Tests for the intent-to-keywords mapping."""

    def test_all_intents_have_keywords(self):
        """All intents except 'other' should have keyword lists."""
        for intent in _INTENT_KEYWORDS:
            assert isinstance(_INTENT_KEYWORDS[intent], list)
            assert len(_INTENT_KEYWORDS[intent]) > 0

    def test_claims_keywords_comprehensive(self):
        """Claims intent should match common claim table names."""
        keywords = _INTENT_KEYWORDS["claims"]
        claim_table_names = ["claims", "claim_items", "invoices", "submissions", "preauth"]
        for name in claim_table_names:
            assert any(kw in name for kw in keywords), f"No keyword matches {name}"

    def test_diagnoses_keywords_comprehensive(self):
        """Diagnoses intent should match common diagnosis table names."""
        keywords = _INTENT_KEYWORDS["diagnoses"]
        diag_table_names = ["diagnosis", "diagnoses", "icd_codes", "conditions"]
        for name in diag_table_names:
            assert any(kw in name for kw in keywords), f"No keyword matches {name}"

    def test_facilities_keywords_comprehensive(self):
        """Facilities intent should match common facility table names."""
        keywords = _INTENT_KEYWORDS["facilities"]
        fac_table_names = ["facilities", "hospitals", "clinics", "providers", "hmo"]
        for name in fac_table_names:
            assert any(kw in name for kw in keywords), f"No keyword matches {name}"

    def test_patients_keywords_comprehensive(self):
        """Patients intent should match common patient table names."""
        keywords = _INTENT_KEYWORDS["patients"]
        pat_table_names = ["patients", "enrollees", "beneficiaries", "members"]
        for name in pat_table_names:
            assert any(kw in name for kw in keywords), f"No keyword matches {name}"


class TestIntentIntegration:
    """Integration tests for intent classification + table filtering."""

    @pytest.mark.asyncio
    async def test_end_to_end_claims_analytics(self):
        """Full flow: claims analytics query → intent → table filter."""
        tables = [
            {"name": "users", "estimated_rows": 100},
            {"name": "claims", "estimated_rows": 10000},
            {"name": "claim_line_items", "estimated_rows": 25000},
            {"name": "facilities", "estimated_rows": 50},
        ]
        
        with patch("app.services.org_sql_pipeline.groq_client.generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = "claims"
            intent = await classify_query_intent("Monthly claims volume by status")
            filtered = filter_tables_by_intent(tables, intent, max_tables=2)
            
            assert intent == "claims"
            assert len(filtered) == 2
            assert all("claim" in t["name"].lower() for t in filtered)

    @pytest.mark.asyncio
    async def test_end_to_end_top_diagnoses(self):
        """Full flow: top diagnoses query → intent → table filter."""
        tables = [
            {"name": "claims", "estimated_rows": 10000},
            {"name": "diagnosis_codes", "estimated_rows": 500},
            {"name": "icd10_mappings", "estimated_rows": 200},
            {"name": "patients", "estimated_rows": 5000},
        ]
        
        with patch("app.services.org_sql_pipeline.groq_client.generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = "diagnoses"
            intent = await classify_query_intent("Top diagnoses last quarter")
            filtered = filter_tables_by_intent(tables, intent, max_tables=2)
            
            assert intent == "diagnoses"
            names = [t["name"].lower() for t in filtered]
            assert any("diagnos" in n or "icd" in n for n in names)

    @pytest.mark.asyncio
    async def test_fallback_on_classification_error(self):
        """On classification failure, should fall back to row-count sorting."""
        tables = [
            {"name": "small_but_relevant", "estimated_rows": 100},
            {"name": "large_unrelated", "estimated_rows": 10000},
        ]
        
        with patch("app.services.org_sql_pipeline.groq_client.generate", new_callable=AsyncMock) as mock_gen:
            mock_gen.side_effect = Exception("API down")
            intent = await classify_query_intent("Any query")
            filtered = filter_tables_by_intent(tables, intent, max_tables=1)
            
            assert intent == "other"
            # Should fall back to row-count sorting
            assert filtered[0]["name"] == "large_unrelated"
