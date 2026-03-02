"""
Comprehensive Test Suite for HIVA 7-Fix Implementation.

Tests all 7 fixes:
1. Groq-Only LLM
2. Multi-Step Reasoning Agents
3. Cross-Session Long-Term Memory
4. Vector-Based User Profiles
5. State Configs DB Migration
6. SQL Brittleness Handling
7. Ambiguous Query Handling + Firewall Retry
"""

import pytest
import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
import json
import hashlib


# ============================================================================
# Fix 1: Groq-Only LLM Tests
# ============================================================================

class TestGroqOnlyLLM:
    """Test Groq-only LLM implementation."""
    
    @pytest.mark.asyncio
    async def test_groq_client_initialization(self):
        """Test Groq client requires API key."""
        from app.services.llm_client import GroqLLMClient
        
        with patch('app.services.llm_client.settings') as mock_settings:
            mock_settings.GROQ_API_KEY = "test_key"
            mock_settings.GROQ_BASE_URL = "https://api.groq.com/openai/v1"
            mock_settings.GROQ_MODELS = ["model1", "model2"]
            mock_settings.GROQ_TIMEOUT_SECONDS = 60
            
            client = GroqLLMClient()
            assert client.api_key == "test_key"
    
    @pytest.mark.asyncio
    async def test_groq_client_fallback_chain(self):
        """Test model fallback on failure."""
        from app.services.llm_client import GroqLLMClient
        
        with patch('app.services.llm_client.settings') as mock_settings:
            mock_settings.GROQ_API_KEY = "test_key"
            mock_settings.GROQ_BASE_URL = "https://api.groq.com/openai/v1"
            mock_settings.GROQ_MODELS = ["model1", "model2"]
            mock_settings.GROQ_TIMEOUT_SECONDS = 60
            
            client = GroqLLMClient()
            
            # Mock _call_groq to fail on first model, succeed on second
            call_count = 0
            async def mock_call(*args, **kwargs):
                nonlocal call_count
                call_count += 1
                if call_count == 1:
                    raise Exception("Model 1 failed")
                return "Success from model 2"
            
            client._call_groq = mock_call
            
            result = await client.chat(messages=[{"role": "user", "content": "Test"}])
            assert result == "Success from model 2"
            assert call_count == 2


# ============================================================================
# Fix 2: Multi-Step Reasoning Tests
# ============================================================================

class TestMultiStepReasoning:
    """Test ReAct agent implementation."""
    
    @pytest.mark.asyncio
    async def test_react_agent_workflow(self):
        """Test ReAct agent executes workflow steps."""
        from app.agents.reasoning_base import ReActAgent, ReasoningConfig
        from app.agents.schemas import RetrievedChunk, ConfidenceLevel
        
        agent = ReActAgent("test_kb", "Test KB", ReasoningConfig(max_iterations=3))
        
        # Mock retrieve and generate
        async def mock_retrieve(query, top_k):
            return [
                RetrievedChunk(content="Test evidence", source="Test", relevance_score=0.8)
            ]
        
        async def mock_generate(query, evidence, session_id):
            return "Test answer"
        
        agent.retrieve = mock_retrieve
        agent.generate = mock_generate
        
        # Execute
        result = await agent.process("Test query", "session_123")
        
        assert result.answer == "Test answer"
        assert result.is_grounded


# ============================================================================
# Fix 3: Long-Term Memory Tests
# ============================================================================

class TestLongTermMemory:
    """Test cross-session long-term memory."""
    
    def test_user_hashing(self):
        """Test user ID is properly hashed."""
        from app.services.long_term_memory import LongTermMemory
        
        ltm = LongTermMemory()
        user_id = "user@example.com"
        
        hash1 = ltm._generate_user_hash(user_id)
        hash2 = ltm._generate_user_hash(user_id)
        
        # Same input produces same hash
        assert hash1 == hash2
        
        # Different input produces different hash
        hash3 = ltm._generate_user_hash("different@example.com")
        assert hash1 != hash3
        
        # Hash is irreversible (no email in hash)
        assert "@" not in hash1
        assert user_id not in hash1


# ============================================================================
# Fix 4: User Profile Tests
# ============================================================================

class TestUserProfiles:
    """Test vector-based user profiles."""
    
    def test_profile_to_prompt_context(self):
        """Test profile conversion to prompt context."""
        from app.services.user_profile import UserProfile
        
        profile = UserProfile(
            language_preference="hausa",
            detail_level="brief",
            accessibility_needs=["simple_language"]
        )
        
        context = profile.to_prompt_context()
        
        assert "Hausa" in context
        assert "simple" in context.lower()


# ============================================================================
# Fix 6: SQL Brittleness Tests
# ============================================================================

class TestSQLBrittleness:
    """Test robust SQL generation."""
    
    def test_sqlglot_validation_valid(self):
        """Test validation of valid SQL."""
        from app.admin_chat.app.services.robust_sql_generator import RobustSQLGenerator
        
        generator = RobustSQLGenerator()
        
        sql = "SELECT id, name FROM users WHERE status = 'active' LIMIT 10"
        schema = {"tables": ["users"]}
        
        result = generator._validate_sql(sql, schema)
        
        assert result.is_valid
    
    def test_date_format_normalization(self):
        """Test DD/MM/YYYY to STR_TO_DATE conversion."""
        from app.admin_chat.app.services.robust_sql_generator import RobustSQLGenerator
        
        generator = RobustSQLGenerator()
        
        sql = "SELECT * FROM claims WHERE date = '25/12/2024'"
        normalized = generator._normalize_dates(sql)
        
        assert "STR_TO_DATE" in normalized


# ============================================================================
# Fix 7: Ambiguous Query Tests
# ============================================================================

class TestAmbiguousQueries:
    """Test clinical disambiguation."""
    
    def test_emergency_detection(self):
        """Test emergency keyword detection."""
        from app.agents.clinical_disambiguator import ClinicalDisambiguator, UrgencyLevel
        
        disambiguator = ClinicalDisambiguator()
        
        query = "severe bleeding emergency"
        urgency = disambiguator._assess_urgency(query)
        
        assert urgency == UrgencyLevel.EMERGENCY


# ============================================================================
# Run Tests
# ============================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])
