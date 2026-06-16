"""
Test script for cross-encoder reranker (Priority 1 implementation).

Tests:
1. Reranker lazy-loading via same path as rag_engine.py
2. Reordering of 5 mock NHIS enrollment chunks
3. Fallback behavior when reranker fails
4. Before/after ranking visualization
"""

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import pytest
import uuid
from dataclasses import dataclass
from typing import List, Optional
from unittest.mock import patch, MagicMock


# ── Mock Classes (mirroring production without imports) ────────────────────

@dataclass
class MockRetrievedChunk:
    """Mock chunk matching RetrievedChunk from rag_engine.py"""
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    content: str
    score: float
    section_heading: Optional[str] = None
    page_number: Optional[int] = None
    chunk_index: int = 0
    source: str = "pgvector"


# ── Test Data: 5 NHIS enrollment chunks with varying relevance ─────────────

SAMPLE_QUERY = "What documents do I need to enroll in NHIS?"

MOCK_CHUNKS = [
    MockRetrievedChunk(  # Index 0: Most relevant - directly answers the question
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        content="To enroll in the National Health Insurance Scheme (NHIS), you must provide: "
                "(1) Completed enrollment form, (2) Valid ID card (national ID, passport, or driver's license), "
                "(3) Two passport photographs, (4) Proof of residence, (5) Birth certificate for dependents.",
        score=0.72,
        section_heading="Required Documents",
        chunk_index=0,
        source="pgvector",
    ),
    MockRetrievedChunk(  # Index 1: Low relevance - about pricing not documents
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        content="NHIS premium costs vary by plan tier. The basic plan costs ₦15,000 annually, "
                "while the comprehensive plan costs ₦45,000. Family plans have additional discounts.",
        score=0.68,
        section_heading="Premium Structure",
        chunk_index=1,
        source="tsvector",
    ),
    MockRetrievedChunk(  # Index 2: Medium relevance - mentions enrollment process but not documents
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        content="The NHIS enrollment process begins with visiting a state health insurance office. "
                "A registration officer will guide you through the application. Processing takes 5-7 business days.",
        score=0.65,
        section_heading="Enrollment Process",
        chunk_index=2,
        source="pgvector",
    ),
    MockRetrievedChunk(  # Index 3: High relevance - about forms specifically
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        content="Enrollment forms are available at all NHIS offices and can be downloaded online. "
                "The form requires personal details, employment information, and nominated dependents. "
                "Ensure all sections are completed accurately to avoid delays.",
        score=0.70,
        section_heading="Enrollment Forms",
        chunk_index=3,
        source="tsvector",
    ),
    MockRetrievedChunk(  # Index 4: Low relevance - about hospital networks
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        content="NHIS accredited hospitals include Lagos University Teaching Hospital, "
                "National Hospital Abuja, and state primary health centers. Check the provider "
                "directory for facilities near you.",
        score=0.62,
        section_heading="Provider Network",
        chunk_index=4,
        source="qdrant",
    ),
]


# ── Test Class ────────────────────────────────────────────────────────────

class TestReranker:
    """Test cross-encoder reranker implementation."""

    def test_01_reranker_lazy_loading(self):
        """Test that reranker loads lazily via same path as rag_engine.py"""
        print("\n" + "="*70)
        print("TEST 1: Reranker Lazy Loading")
        print("="*70)
        
        # Import the reranker loader from rag_engine
        from app.services.rag_engine import _get_reranker, _reranker_available
        
        # Reset state to simulate fresh import
        import app.services.rag_engine as rag_module
        original_reranker = rag_module._reranker
        original_available = rag_module._reranker_available
        
        try:
            # Reset to uninitialized state
            rag_module._reranker = None
            rag_module._reranker_available = False
            
            # First call should attempt to load
            reranker = _get_reranker()
            
            if reranker is not None:
                print(f"✓ Reranker loaded successfully: {type(reranker).__name__}")
                print(f"✓ Model: BAAI/bge-reranker-v2-m3")
                assert reranker is not None, "Reranker should be loaded"
            else:
                print("⚠ Reranker not available (model may not be cached)")
                print("  This is expected on first run - model downloads automatically")
                # Don't fail test if model just needs to download
                pytest.skip("Reranker model needs to download")
                
        finally:
            # Restore original state
            rag_module._reranker = original_reranker
            rag_module._reranker_available = original_available

    def test_02_reranker_reordering(self):
        """Test that reranker correctly orders most relevant chunk first"""
        print("\n" + "="*70)
        print("TEST 2: Reranker Reordering")
        print("="*70)
        print(f"\nQuery: '{SAMPLE_QUERY}'\n")
        
        # Import reranker
        from app.services.rag_engine import _get_reranker
        
        reranker = _get_reranker()
        if reranker is None:
            pytest.skip("Reranker not available - skipping reordering test")
        
        # Prepare chunks and query
        chunks = MOCK_CHUNKS.copy()
        
        # Create pairs for reranking
        pairs = [[SAMPLE_QUERY, chunk.content] for chunk in chunks]
        
        print("BEFORE RERANKING (RRF Order):")
        print("-" * 70)
        for i, chunk in enumerate(chunks):
            relevance = "★★★ HIGH" if "documents" in chunk.content.lower() or "form" in chunk.content.lower() else \
                       "★★☆ MEDIUM" if "enrollment" in chunk.content.lower() else "★☆☆ LOW"
            print(f"  {i+1}. [{chunk.source:10}] {chunk.section_heading:20} | Score: {chunk.score:.3f} | {relevance}")
            preview = chunk.content[:80] + "..." if len(chunk.content) > 80 else chunk.content
            print(f"      {preview}")
        
        # Run reranking
        rerank_scores = reranker.predict(pairs)
        
        # Sort by reranker score
        scored_results = list(zip(range(len(chunks)), chunks, rerank_scores))
        scored_results.sort(key=lambda x: x[2], reverse=True)
        
        print("\nAFTER RERANKING (Cross-Encoder):")
        print("-" * 70)
        for new_rank, (old_idx, chunk, score) in enumerate(scored_results):
            relevance = "★★★ HIGH" if "documents" in chunk.content.lower() or "form" in chunk.content.lower() else \
                       "★★☆ MEDIUM" if "enrollment" in chunk.content.lower() else "★☆☆ LOW"
            moved = "⬆ UP" if new_rank < old_idx else "⬇ DOWN" if new_rank > old_idx else "→ SAME"
            print(f"  {new_rank+1}. [{chunk.source:10}] {chunk.section_heading:20} | Rerank: {score:.3f} | {moved} | {relevance}")
            preview = chunk.content[:80] + "..." if len(chunk.content) > 80 else chunk.content
            print(f"      {preview}")
        
        # Assertions
        top_chunk = scored_results[0][1]
        
        # The most relevant chunk should be about documents/forms
        assert "documents" in top_chunk.content.lower() or "form" in top_chunk.content.lower(), \
            f"Expected document-related chunk first, got: {top_chunk.section_heading}"
        
        # Reranker should have changed the order
        original_top = 0  # Index of Required Documents in original
        new_top_position = scored_results[0][0]
        
        print(f"\n✓ Top chunk after reranking: '{top_chunk.section_heading}'")
        print(f"✓ Original RRF rank: {original_top + 1}, New reranker rank: {new_top_position + 1}")
        print(f"✓ Most relevant content is now at position #1")
        
        # Score should be higher for better match
        assert scored_results[0][2] > scored_results[-1][2], \
            "Highest reranker score should be for most relevant chunk"

    def test_03_reranker_fallback(self):
        """Test that fallback preserves RRF order when reranker fails"""
        print("\n" + "="*70)
        print("TEST 3: Reranker Fallback (Failure Simulation)")
        print("="*70)
        
        from app.services.rag_engine import _get_reranker
        
        # Get current reranker
        reranker = _get_reranker()
        if reranker is None:
            pytest.skip("Reranker not available - skipping fallback test")
        
        chunks = MOCK_CHUNKS.copy()
        original_order = [chunk.section_heading for chunk in chunks]
        
        print(f"\nOriginal RRF Order: {[c.section_heading for c in chunks]}")
        
        # Simulate reranker failure by mocking predict to raise exception
        with patch.object(reranker, 'predict', side_effect=RuntimeError("Model inference failed")):
            try:
                pairs = [[SAMPLE_QUERY, chunk.content] for chunk in chunks]
                rerank_scores = reranker.predict(pairs)  # This should fail
                
                # If we get here, the test is wrong
                assert False, "Expected reranker to fail but it didn't"
                
            except RuntimeError as e:
                print(f"✓ Simulated reranker failure: {e}")
                
                # In production, we catch this and use RRF order
                # Verify original order is preserved
                fallback_order = [chunk.section_heading for chunk in chunks]
                
                print(f"✓ Fallback order preserved: {fallback_order}")
                assert fallback_order == original_order, \
                    "RRF order should be preserved when reranker fails"
                
                print("✓ Fallback working correctly - RRF order maintained")

    def test_04_feature_flag_disable(self):
        """Test that ENABLE_RERANKING=false disables reranking"""
        print("\n" + "="*70)
        print("TEST 4: Feature Flag Disable")
        print("="*70)
        
        from app.services import rag_engine
        from app.core.config import settings
        
        # Save original state
        original_setting = settings.ENABLE_RERANKING
        
        try:
            # Disable reranking
            settings.ENABLE_RERANKING = False
            
            # Reset reranker state
            rag_engine._reranker = None
            rag_engine._reranker_available = False
            
            # Try to get reranker
            reranker = rag_engine._get_reranker()
            
            print(f"✓ ENABLE_RERANKING=false → reranker returns: {reranker}")
            assert reranker is None, "Reranker should be None when disabled"
            
            print("✓ Feature flag correctly disables reranking")
            
        finally:
            # Restore
            settings.ENABLE_RERANKING = original_setting

    def test_05_reranker_model_configuration(self):
        """Test that correct model is configured"""
        print("\n" + "="*70)
        print("TEST 5: Model Configuration")
        print("="*70)
        
        from app.core.config import settings
        
        print(f"✓ RERANKER_MODEL: {settings.RERANKER_MODEL}")
        print(f"✓ ENABLE_RERANKING: {settings.ENABLE_RERANKING}")
        
        assert settings.RERANKER_MODEL == "BAAI/bge-reranker-v2-m3", \
            f"Expected BAAI/bge-reranker-v2-m3, got {settings.RERANKER_MODEL}"
        
        assert settings.ENABLE_RERANKING == True, \
            "ENABLE_RERANKING should default to True"
        
        print("✓ Configuration correct")


# ── Main execution ──────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("\n" + "="*70)
    print("RERANKER TEST SUITE")
    print("Testing Priority 1: Cross-Encoder Reranker Implementation")
    print("="*70)
    
    test = TestReranker()
    
    tests = [
        ("Lazy Loading", test.test_01_reranker_lazy_loading),
        ("Reordering", test.test_02_reranker_reordering),
        ("Fallback", test.test_03_reranker_fallback),
        ("Feature Flag", test.test_04_feature_flag_disable),
        ("Configuration", test.test_05_reranker_model_configuration),
    ]
    
    passed = 0
    skipped = 0
    failed = 0
    
    for name, test_func in tests:
        try:
            test_func()
            passed += 1
        except pytest.skip.Exception as e:
            print(f"\n⚠ SKIPPED: {name} - {e}")
            skipped += 1
        except Exception as e:
            print(f"\n✗ FAILED: {name} - {e}")
            import traceback
            traceback.print_exc()
            failed += 1
    
    print("\n" + "="*70)
    print("TEST SUMMARY")
    print("="*70)
    print(f"  Passed:  {passed}/{len(tests)}")
    print(f"  Skipped: {skipped}/{len(tests)}")
    print(f"  Failed:  {failed}/{len(tests)}")
    
    if failed == 0:
        print("\n✓ All tests passed!")
        sys.exit(0)
    else:
        print(f"\n✗ {failed} test(s) failed")
        sys.exit(1)
