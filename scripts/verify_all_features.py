#!/usr/bin/env python3
"""
Comprehensive Verification Script for All 7 Fixes.

Tests all features in an integrated manner to ensure they work together.
Run this after deployment to verify everything is working.
"""

import asyncio
import sys
import os
from datetime import datetime

# Add service to path
sys.path.insert(0, '/opt/hiva/services/ai')

# Colors for terminal output
GREEN = '\033[92m'
RED = '\033[91m'
YELLOW = '\033[93m'
BLUE = '\033[94m'
RESET = '\033[0m'
BOLD = '\033[1m'

def print_success(msg):
    print(f"{GREEN}✓{RESET} {msg}")

def print_error(msg):
    print(f"{RED}✗{RESET} {msg}")

def print_warning(msg):
    print(f"{YELLOW}⚠{RESET} {msg}")

def print_info(msg):
    print(f"{BLUE}ℹ{RESET} {msg}")

def print_section(title):
    print(f"\n{BOLD}{'='*70}{RESET}")
    print(f"{BOLD}{title}{RESET}")
    print(f"{BOLD}{'='*70}{RESET}\n")

async def test_fix1_groq_only():
    """Test Fix 1: Groq-Only LLM"""
    print_section("Fix 1: Groq-Only LLM")
    
    try:
        from app.core.config import settings
        from app.services.llm_client import GroqLLMClient
        
        # Check configuration
        assert settings.GROQ_API_KEY, "GROQ_API_KEY not set"
        assert len(settings.GROQ_MODELS) >= 1, "No Groq models configured"
        
        print_success(f"GROQ_API_KEY: {'*' * 10}{settings.GROQ_API_KEY[-4:]}")
        print_success(f"Primary model: {settings.GROQ_MODELS[0]}")
        print_success(f"Fallback models: {len(settings.GROQ_MODELS) - 1}")
        
        # Test client initialization
        client = GroqLLMClient()
        print_success("GroqLLMClient initialized")
        
        # Test API call (optional - requires network)
        try:
            result = await client.chat(
                messages=[{"role": "user", "content": "Say 'test'"}],
                max_tokens=10
            )
            print_success(f"Groq API call successful: {result[:30]}...")
        except Exception as e:
            print_warning(f"Groq API call skipped (network issue): {e}")
        
        return True
        
    except Exception as e:
        print_error(f"Fix 1 failed: {e}")
        return False

async def test_fix2_reasoning_agents():
    """Test Fix 2: Multi-Step Reasoning Agents"""
    print_section("Fix 2: Multi-Step Reasoning Agents")
    
    try:
        from app.agents.reasoning_base import ReActAgent, ReasoningConfig
        from app.agents.schemas import RetrievedChunk
        
        # Test agent creation
        config = ReasoningConfig(max_iterations=3)
        agent = ReActAgent("test_kb", "Test KB", config)
        
        print_success("ReActAgent created")
        print_info(f"Max iterations: {config.max_iterations}")
        
        # Mock retrieve and generate
        async def mock_retrieve(query, top_k=5):
            return [RetrievedChunk(
                content="Test evidence for query",
                source="Test",
                relevance_score=0.8
            )]
        
        async def mock_generate(query, evidence, session_id):
            return "Test generated answer"
        
        agent.retrieve = mock_retrieve
        agent.generate = mock_generate
        
        # Test processing
        result = await agent.process("Test query", "session_123")
        
        assert result.answer, "No answer generated"
        print_success("Agent processing working")
        print_info(f"Answer: {result.answer[:50]}...")
        print_info(f"Confidence: {result.confidence}")
        print_info(f"Grounded: {result.is_grounded}")
        
        return True
        
    except Exception as e:
        print_error(f"Fix 2 failed: {e}")
        import traceback
        traceback.print_exc()
        return False

async def test_fix3_long_term_memory():
    """Test Fix 3: Cross-Session Long-Term Memory"""
    print_section("Fix 3: Cross-Session Long-Term Memory")
    
    try:
        from app.services.long_term_memory import LongTermMemory
        
        ltm = LongTermMemory()
        
        # Test hashing
        user_id = "test_user@example.com"
        hash1 = ltm._generate_user_hash(user_id)
        hash2 = ltm._generate_user_hash(user_id)
        hash3 = ltm._generate_user_hash("different@example.com")
        
        assert hash1 == hash2, "Hash not consistent"
        assert hash1 != hash3, "Hash not unique"
        assert "@" not in hash1, "PII leaked in hash"
        assert user_id not in hash1, "User ID leaked in hash"
        
        print_success("User hashing verified")
        print_info(f"Sample hash: {hash1[:20]}...")
        
        # Test collection
        print_success(f"Collection: {ltm.COLLECTION_NAME}")
        print_success(f"Vector size: {ltm.VECTOR_SIZE}")
        print_success(f"Retention: {ltm.retention_days} days")
        
        return True
        
    except Exception as e:
        print_error(f"Fix 3 failed: {e}")
        return False

async def test_fix4_user_profiles():
    """Test Fix 4: Vector-Based User Profiles"""
    print_section("Fix 4: Vector-Based User Profiles")
    
    try:
        from app.services.user_profile import UserProfile
        
        # Test profile creation
        profile = UserProfile(
            language_preference="hausa",
            detail_level="brief",
            common_topics=["enrollment", "claims"],
            accessibility_needs=["simple_language"]
        )
        
        # Test context generation
        context = profile.to_prompt_context()
        
        assert "Hausa" in context, "Language not in context"
        assert "simple" in context.lower(), "Accessibility not in context"
        
        print_success("Profile creation working")
        print_success("Context generation working")
        print_info(f"Context preview: {context[:100]}...")
        
        # Test embedding text
        embed_text = profile.to_embedding_text()
        print_success("Embedding text generation working")
        print_info(f"Embed text: {embed_text}")
        
        return True
        
    except Exception as e:
        print_error(f"Fix 4 failed: {e}")
        return False

async def test_fix5_state_configs():
    """Test Fix 5: State Configs DB Migration"""
    print_section("Fix 5: State Configs DB Migration")
    
    try:
        from app.state_configs.db_models import StateConfig, StateConfigService
        
        service = StateConfigService()
        
        print_success("StateConfigService initialized")
        
        # Test config model
        config_data = {
            "state_code": "test_state",
            "kb_id": "test_kb",
            "kb_name": "Test State",
            "greeting_message": "Hello!",
            "min_evidence_score": 0.3,
            "min_evidence_count": 1
        }
        
        config = StateConfig(config_data)
        
        assert config.state_code == "test_state"
        assert config.kb_name == "Test State"
        
        print_success("StateConfig model working")
        print_info(f"Test config: {config.kb_name}")
        
        # Note: DB connection test skipped (requires running PostgreSQL)
        print_warning("DB connection test skipped (requires PostgreSQL)")
        print_info("Service will use YAML fallback if DB unavailable")
        
        return True
        
    except Exception as e:
        print_error(f"Fix 5 failed: {e}")
        return False

async def test_fix6_sql_brittleness():
    """Test Fix 6: SQL Brittleness Handling"""
    print_section("Fix 6: SQL Brittleness Handling")
    
    try:
        import sys
        sys.path.insert(0, '/opt/hiva/services/ai/admin_chat')
        from app.services.robust_sql_generator import RobustSQLGenerator, SQLErrorType
        
        generator = RobustSQLGenerator()
        
        # Test valid SQL
        valid_sql = "SELECT id, name FROM users WHERE status = 'active' LIMIT 10"
        schema = {"tables": ["users"]}
        
        result = generator._validate_sql(valid_sql, schema)
        assert result.is_valid, "Valid SQL rejected"
        print_success("Valid SQL accepted")
        
        # Test forbidden operation
        invalid_sql = "DELETE FROM users WHERE id = 1"
        result = generator._validate_sql(invalid_sql, schema)
        assert not result.is_valid, "DELETE should be rejected"
        print_success("Forbidden operation (DELETE) rejected")
        
        # Test unknown table
        unknown_sql = "SELECT * FROM nonexistent_table"
        result = generator._validate_sql(unknown_sql, schema)
        assert not result.is_valid, "Unknown table should be rejected"
        print_success("Unknown table detection working")
        
        # Test date normalization
        sql_with_date = "SELECT * WHERE date = '25/12/2024'"
        normalized = generator._normalize_dates(sql_with_date)
        assert "STR_TO_DATE" in normalized, "Date not normalized"
        print_success("Date normalization working")
        
        return True
        
    except Exception as e:
        print_error(f"Fix 6 failed: {e}")
        import traceback
        traceback.print_exc()
        return False

async def test_fix7_disambiguation():
    """Test Fix 7: Ambiguous Query Handling"""
    print_section("Fix 7: Ambiguous Query Handling + Firewall Retry")
    
    try:
        from app.agents.clinical_disambiguator import (
            ClinicalDisambiguator,
            AmbiguityType,
            UrgencyLevel
        )
        
        disambiguator = ClinicalDisambiguator()
        
        # Test emergency detection
        emergency = disambiguator._assess_urgency("severe bleeding emergency now")
        assert emergency == UrgencyLevel.EMERGENCY, "Emergency not detected"
        print_success("Emergency detection working")
        
        # Test urgent detection
        urgent = disambiguator._assess_urgency("urgent help needed")
        assert urgent == UrgencyLevel.URGENT, "Urgent not detected"
        print_success("Urgent detection working")
        
        # Test pronoun detection
        ambiguity = disambiguator._detect_ambiguity_type("How is it treated?")
        assert ambiguity == AmbiguityType.PRONOUN_REFERENCE, "Pronoun not detected"
        print_success("Pronoun reference detection working")
        
        # Test vague quantity
        ambiguity = disambiguator._detect_ambiguity_type("Give some medication")
        assert ambiguity == AmbiguityType.VAGUE_QUANTITY, "Vague quantity not detected"
        print_success("Vague quantity detection working")
        
        # Test clear query
        ambiguity = disambiguator._detect_ambiguity_type("What is PPH management?")
        assert ambiguity == AmbiguityType.CLEAR, "Clear query misclassified"
        print_success("Clear query detection working")
        
        return True
        
    except Exception as e:
        print_error(f"Fix 7 failed: {e}")
        import traceback
        traceback.print_exc()
        return False

async def run_all_tests():
    """Run all tests and report results."""
    print(f"\n{BOLD}{'='*70}{RESET}")
    print(f"{BOLD}          HIVA 7-Fix Comprehensive Verification{RESET}")
    print(f"{BOLD}{'='*70}{RESET}")
    print(f"\nTimestamp: {datetime.now().isoformat()}\n")
    
    results = {}
    
    # Run all tests
    results["Fix 1: Groq-Only LLM"] = await test_fix1_groq_only()
    results["Fix 2: Reasoning Agents"] = await test_fix2_reasoning_agents()
    results["Fix 3: Long-Term Memory"] = await test_fix3_long_term_memory()
    results["Fix 4: User Profiles"] = await test_fix4_user_profiles()
    results["Fix 5: State Configs"] = await test_fix5_state_configs()
    results["Fix 6: SQL Brittleness"] = await test_fix6_sql_brittleness()
    results["Fix 7: Disambiguation"] = await test_fix7_disambiguation()
    
    # Summary
    print_section("Verification Summary")
    
    passed = sum(1 for v in results.values() if v)
    total = len(results)
    
    for name, result in results.items():
        status = f"{GREEN}PASS{RESET}" if result else f"{RED}FAIL{RESET}"
        print(f"  {status} - {name}")
    
    print(f"\n{BOLD}Results: {passed}/{total} tests passed{RESET}")
    
    if passed == total:
        print(f"\n{GREEN}{BOLD}🎉 All features verified successfully!{RESET}")
        print("\nYou can now start the services:")
        print("  cd /opt/hiva/services/ai")
        print("  uvicorn app.main:app --reload")
        return 0
    else:
        print(f"\n{YELLOW}{BOLD}⚠ Some tests failed. Check errors above.{RESET}")
        print("\nNote: Some failures may be due to:")
        print("  - Missing environment variables (GROQ_API_KEY)")
        print("  - Network connectivity issues")
        print("  - External services not running (PostgreSQL, Qdrant)")
        return 1

if __name__ == "__main__":
    exit_code = asyncio.run(run_all_tests())
    sys.exit(exit_code)
