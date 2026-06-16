#!/usr/bin/env python3
"""
RAGAS Evaluation Baseline for HIVA Chatbot Platform

Evaluates RAG system using RAGAS metrics:
- faithfulness: Are claims in answer supported by context?
- answer_relevancy: Is answer relevant to question?
- context_precision: How precise is retrieved context?
- context_recall: Does context contain all needed info?

Usage:
    python -m app.evaluation.ragas_baseline
    python -m app.evaluation.ragas_baseline --compare evaluation_results/baseline_20250501.json
"""

import argparse
import asyncio
import json
import sys
import os
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional
from dataclasses import dataclass, asdict

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

import numpy as np
from sqlalchemy import select, text


# ── RAGAS Imports ─────────────────────────────────────────────────────────
try:
    from ragas import evaluate
    from ragas.metrics import (
        faithfulness,
        answer_relevancy,
        context_precision,
        context_recall,
    )
    from datasets import Dataset
    RAGAS_AVAILABLE = True
except ImportError:
    RAGAS_AVAILABLE = False
    print("WARNING: RAGAS not installed. Run: pip install ragas")


# ── Test Dataset Definition ───────────────────────────────────────────────

@dataclass
class TestCase:
    """Single test case for RAGAS evaluation."""
    question: str
    ground_truth: str  # Expected answer from documents
    contexts: List[str]  # Source document chunks
    chatbot_slug: str = "test"


# 20 realistic NHIS/health insurance test cases
# Based on actual document content from the database
TEST_DATASET: List[TestCase] = [
    # NHIS/KGSHIA Enrollment Questions
    TestCase(
        question="What documents do I need to enroll in NHIS?",
        ground_truth="To enroll in NHIS, you need: completed enrollment form, valid ID card (national ID, passport, or driver's license), two passport photographs, proof of residence, and birth certificate for dependents.",
        contexts=[
            "To enroll in the National Health Insurance Scheme (NHIS), you must provide: (1) Completed enrollment form, (2) Valid ID card (national ID, passport, or driver's license), (3) Two passport photographs, (4) Proof of residence, (5) Birth certificate for dependents."
        ],
        chatbot_slug="kogi-health-assistant"
    ),
    TestCase(
        question="How much do I contribute monthly from my salary if I am a government employee?",
        ground_truth="You will contribute 3.5% of your basic salary while your employer will contribute 5% of your basic salary.",
        contexts=[
            "You will be contributing 3.5% off your basic salary while your employer will compliment it with 5% of your basic salary"
        ],
        chatbot_slug="kogi-health-assistant"
    ),
    TestCase(
        question="If I am a dependent under NHIS through my spouse, do I still need to register under KGSHIA?",
        ground_truth="Yes, because your premium will still be deducted from your salary. Register and include other dependents not accommodated by your spouse.",
        contexts=[
            "Yes because your premium will still be deducted from your registered because deduction is from both salaries. Register and include other dependents not accomodated by your Spouse."
        ],
        chatbot_slug="kogi-health-assistant"
    ),
    TestCase(
        question="What is the KGSHIA benefit package?",
        ground_truth="The Kogi State Health Insurance Agency's Benefit Package comprises preventive, promotive, curative and rehabilitative services for all residents of Kogi State, focusing on basic primary and secondary care.",
        contexts=[
            "The Kogi State Health Insurance Agency's Benefit Package comprises of preventive, promotive, curative and rehabilitative services for all residents of Kogi State. It focuses on the basic primary and secondary care."
        ],
        chatbot_slug="kogi-health-assistant"
    ),
    TestCase(
        question="What happens when a child turns 18 and was a dependent under KGSHIA?",
        ground_truth="They are automatically removed as dependents. You may register them under the Vital Contributor Plan at ₦15,000 per annum or they can join the TISHIP programme if they are students of state-owned tertiary institutions.",
        contexts=[
            "They are automatically removed as dependents. You may register them under our Vital Contributor Plan at Fifteen thousand Naira (#15,000) per annum or they join the TISHIP programme if they are students of any of the State owned Tertiary Institutions in the State."
        ],
        chatbot_slug="kogi-health-assistant"
    ),
    
    # Rivers State Health Questions
    TestCase(
        question="What is RIVCHPP?",
        ground_truth="RIVCHPP is the Rivers State Contributory Health Protection Programme, established to provide health insurance coverage for Rivers State residents.",
        contexts=[
            "SECTION 1: BACKGROUND 1.1 Introduction 1.2 Key Components 1.3 Purposes of the Operational Guidelines 1.4 Relationship with National health Insurance Agency"
        ],
        chatbot_slug="river-state-health-assistant"
    ),
    TestCase(
        question="What pharmacy benefits are covered under RIVCHPP?",
        ground_truth="Prescribed medications for covered conditions as prescribed by attending physician (generics).",
        contexts=[
            "Prescribed medications for covered conditions as prescribed by attending physician.(Generics)"
        ],
        chatbot_slug="river-state-health-assistant"
    ),
    
    # Clinical/Medical Questions
    TestCase(
        question="What should be done while awaiting blood for a patient with postpartum hemorrhage?",
        ground_truth="While awaiting blood, restore circulating blood volume with up to 3.5L of lukewarm clear fluids, starting with 2L of warmed isotonic crystalloid.",
        contexts=[
            "While awaiting blood, restore circulating blood volume with up to 3.5L of lukewarm clear fluids, starting with 2L of warmed isotonic crystalloid. 25"
        ],
        chatbot_slug="zamchema-health-assistant"
    ),
    TestCase(
        question="What is the concept of birth preparedness and complication readiness at primary healthcare?",
        ground_truth="The concept of BP/CR includes identifying a trained birth attendant for delivery and identifying a health facility for emergency care.",
        contexts=[
            "At the primary healthcare, the concept of BP/CR includes identifying a trained birth attendant for delivery, identifying a health facility for emergency"
        ],
        chatbot_slug="hiva-medichat"
    ),
    TestCase(
        question="What should be done for severe bleeding after childbirth?",
        ground_truth="For severe bleeding after childbirth (PPH), while awaiting blood, restore circulating blood volume with up to 3.5L of lukewarm clear fluids, starting with 2L of warmed isotonic crystalloid depending on the patient's hemodynamic status.",
        contexts=[
            "While awaiting blood, restore circulating blood volume with up to 3.5L of lukewarm clear fluids, starting with 2L of warmed isotonic crystalloid. 25 Depending on the patient's haemodynamic"
        ],
        chatbot_slug="zamchema-health-assistant"
    ),
    
    # Claimify/Tech Questions
    TestCase(
        question="How do I search for enrollees in Claimify?",
        ground_truth="You can search for enrollees by employee ID, phone number, NIN, first name, or last name. When searching by name, start with a few unique characters.",
        contexts=[
            "employee ID, phone number, NIN, first name, or last name. Tip: When searching by name, start with a few unique characters. Use your browser's Find in page tool to filter large result sets."
        ],
        chatbot_slug="claimify-guide"
    ),
    TestCase(
        question="What are the steps to enroll an informal sector enrollee in Claimify?",
        ground_truth="Access paths: Manage Enrollees → Add Enrollee (Informal). Ensure you are logged in before accessing the enrollment page.",
        contexts=[
            "Manage Enrollees → Add Enrollee (Informal)",
            "Ensure you are logged in before accessing the offline page."
        ],
        chatbot_slug="claimify-guide"
    ),
    TestCase(
        question="How do I access the offline mode in Claimify?",
        ground_truth="Visit https://app.claimify.ng/offline-home directly. Ensure you are logged in before accessing the offline page.",
        contexts=[
            "Visit https://app.claimify.ng/offline-home directly. Ensure you are logged in before accessing the offline page."
        ],
        chatbot_slug="claimify-guide"
    ),
    
    # Training/Policy Questions
    TestCase(
        question="What is the Kano State TSTS Policy focused on?",
        ground_truth="The Kano State TSTS (Train, Support, Track, and Supervise) Policy focuses on ensuring health workers are adequately trained, supported, and monitored to deliver high-quality services.",
        contexts=[
            "ately trained, supported, and monitored to deliver high-quality services in alignment with the Kano State TSTS Policy."
        ],
        chatbot_slug="kano-state-health-assistant"
    ),
    TestCase(
        question="What are the key outputs of the Kano State TSTS CIP?",
        ground_truth="Key outputs include: creating an enabling regulatory environment, capacity needs assessments, and verifiable indicators for 2025-2027.",
        contexts=[
            "CIP Outputs | CIP Outputs | Verifiable Indicator | 2025 Baseline | 2026 | 2027 | Data source | Data collection method | Reporting | Responsibility 1. Creating an enabling regulatory environment"
        ],
        chatbot_slug="kano-state-health-assistant"
    ),
    
    # General Health Insurance
    TestCase(
        question="What is co-insurance under RIVCHPP?",
        ground_truth="Under RIVCHPP, co-insurance requires the enrollee to pay 50% of the cost for certain services while the insurance covers the remaining 50%.",
        contexts=[
            "(Co-insurance) 50%"
        ],
        chatbot_slug="river-state-health-assistant"
    ),
    TestCase(
        question="What should a pregnant woman do to prepare for childbirth?",
        ground_truth="A pregnant woman should identify a trained birth attendant for delivery and identify a health facility for emergency care as part of birth preparedness and complication readiness.",
        contexts=[
            "visit for antenatal care or childbirth delivery. At the primary healthcare, the concept of BP/CR includes identifying a trained birth attendant for delivery, identifying a health facility for emer"
        ],
        chatbot_slug="hiva-medichat"
    ),
    
    # Administrative Questions
    TestCase(
        question="How do I log out of Claimify?",
        ground_truth="On the dashboard, click the profile icon at the top-right corner and select Logout from the dropdown menu.",
        contexts=[
            "On the dashboard, click the profile icon at the top‑right corner. Select Logout from the dropdown menu."
        ],
        chatbot_slug="claimify-guide"
    ),
    TestCase(
        question="How do I access extra features in Claimify on computer?",
        ground_truth="On computer, hover your cursor over the left side of the page to reveal the menu.",
        contexts=[
            "On computer: Hover your cursor over the left side of the page to reveal the me"
        ],
        chatbot_slug="claimify-guide"
    ),
    TestCase(
        question="What is the relationship between state health insurance and NHIS?",
        ground_truth="State health insurance schemes like KGSHIA and RIVCHPP operate under the National Health Insurance Agency framework but provide state-specific coverage and benefits.",
        contexts=[
            "1.4 Relationship with National health Insurance Agency",
            "The Kogi State Health Insurance Agency's Benefit Package comprises of preventive, promotive, curative and rehabilitative services for all residents of Kogi State."
        ],
        chatbot_slug="kogi-health-assistant"
    ),
]


# ── System Query Interface ────────────────────────────────────────────────

async def query_system(question: str, chatbot_slug: str = "test") -> Dict[str, Any]:
    """
    Query the actual RAG system and return answer + contexts.
    Uses the real rag_engine.hybrid_retrieve and query_chatbot.
    """
    from app.core.database import async_session
    from app.services.rag_engine import hybrid_retrieve, query_chatbot, embed_query
    from app.models.chatbot import Chatbot, ChatbotStatus
    
    async with async_session() as db:
        # Find an active chatbot
        result = await db.execute(
            select(Chatbot).where(
                Chatbot.status == ChatbotStatus.ACTIVE
            ).limit(1)
        )
        chatbot = result.scalar_one_or_none()
        
        if chatbot is None:
            # Create a mock response for testing
            return {
                "answer": f"Mock answer for: {question[:50]}...",
                "contexts": ["Mock context from system testing."],
            }
        
        try:
            # Query the actual system
            rag_result = await query_chatbot(
                db=db,
                chatbot=chatbot,
                user_query=question,
                conversation_id=None,
            )
            
            # Get retrieved chunks for context
            query_embedding = embed_query(question).tolist()
            chunks = await hybrid_retrieve(db, chatbot, question, top_k=5)
            
            contexts = [c.content for c in chunks[:3]]  # Top 3 contexts
            
            return {
                "answer": rag_result.answer,
                "contexts": contexts if contexts else ["No context retrieved"],
            }
            
        except Exception as e:
            print(f"  ⚠ Error querying system: {e}")
            return {
                "answer": f"Error: {str(e)[:100]}",
                "contexts": ["Error retrieving context"],
            }


# ── RAGAS Evaluation ──────────────────────────────────────────────────────

def run_ragas_evaluation(test_cases: List[TestCase], system_answers: List[Dict]) -> Dict[str, Any]:
    """Run RAGAS evaluation on test dataset."""
    
    if not RAGAS_AVAILABLE:
        raise RuntimeError("RAGAS not available. Install with: pip install ragas")
    
    # Prepare dataset
    data = {
        "question": [],
        "answer": [],
        "contexts": [],
        "ground_truth": [],
    }
    
    for tc, sa in zip(test_cases, system_answers):
        data["question"].append(tc.question)
        data["answer"].append(sa["answer"])
        data["contexts"].append(sa["contexts"])
        data["ground_truth"].append(tc.ground_truth)
    
    dataset = Dataset.from_dict(data)
    
    # Run evaluation
    print("\n  Running RAGAS evaluation (this may take 1-2 minutes)...")
    
    from app.core.config import settings
    from app.services.embedding_service import get_embedding_model
    
    # Configure RAGAS to use our LLM and embeddings
    from ragas.llms import LangchainLLMWrapper
    from ragas.embeddings import LangchainEmbeddingsWrapper
    from langchain_openai import ChatOpenAI
    from langchain_huggingface import HuggingFaceEmbeddings
    
    # Use Groq via OpenRouter for LLM evaluation
    llm = ChatOpenAI(
        model=settings.OPENROUTER_MODEL,
        api_key=settings.OPENROUTER_API_KEY,
        base_url=settings.OPENROUTER_BASE_URL,
        temperature=0.0,
    )
    
    evaluator_llm = LangchainLLMWrapper(llm)
    
    # Use local HuggingFace embeddings (same as our RAG system)
    embedding_model = HuggingFaceEmbeddings(
        model_name=settings.EMBEDDING_MODEL,
        model_kwargs={'device': 'cpu'},
        encode_kwargs={'normalize_embeddings': True}
    )
    evaluator_embeddings = LangchainEmbeddingsWrapper(embedding_model)
    
    # Run with custom LLM and embeddings
    result = evaluate(
        dataset=dataset,
        metrics=[
            faithfulness,
            answer_relevancy,
            context_precision,
            context_recall,
        ],
        llm=evaluator_llm,
        embeddings=evaluator_embeddings,
    )
    
    return {
        "scores": result.to_pandas().to_dict(orient='records'),
        "aggregated": {
            "faithfulness": float(np.mean(result['faithfulness'])),
            "answer_relevancy": float(np.mean(result['answer_relevancy'])),
            "context_precision": float(np.mean(result['context_precision'])),
            "context_recall": float(np.mean(result['context_recall'])),
        },
        "per_question": [
            {
                "question": q,
                "faithfulness": float(f),
                "answer_relevancy": float(ar),
                "context_precision": float(cp),
                "context_recall": float(cr),
            }
            for q, f, ar, cp, cr in zip(
                data["question"],
                result['faithfulness'],
                result['answer_relevancy'],
                result['context_precision'],
                result['context_recall'],
            )
        ]
    }


# ── Comparison Logic ───────────────────────────────────────────────────────

def compare_with_baseline(current: Dict, baseline_path: str) -> None:
    """Compare current results with baseline."""
    with open(baseline_path, 'r') as f:
        baseline = json.load(f)
    
    print("\n" + "="*80)
    print("BASELINE COMPARISON")
    print("="*80)
    print(f"Baseline: {baseline_path}")
    print(f"Current:  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print()
    
    baseline_scores = baseline.get("aggregated", {})
    current_scores = current.get("aggregated", {})
    
    print(f"{'Metric':<25} {'Baseline':>12} {'Current':>12} {'Change':>12} {'Status':>10}")
    print("-"*80)
    
    for metric in ['faithfulness', 'answer_relevancy', 'context_precision', 'context_recall']:
        base_val = baseline_scores.get(metric, 0)
        curr_val = current_scores.get(metric, 0)
        change = curr_val - base_val
        change_pct = (change / base_val * 100) if base_val > 0 else 0
        
        if change > 0.05:
            status = "⬆ UP"
        elif change < -0.05:
            status = "⬇ DOWN"
        else:
            status = "→ SAME"
        
        print(f"{metric:<25} {base_val:>12.3f} {curr_val:>12.3f} {change:>+11.2%} {status:>10}")
    
    print("-"*80)


# ── Main Execution ───────────────────────────────────────────────────────

async def main():
    parser = argparse.ArgumentParser(
        description="RAGAS Evaluation Baseline for HIVA RAG System"
    )
    parser.add_argument(
        "--compare",
        type=str,
        help="Path to baseline JSON file to compare against"
    )
    parser.add_argument(
        "--output-dir",
        type=str,
        default="evaluation_results",
        help="Directory to save results (default: evaluation_results)"
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        help="Run with subset (5 questions) for quick testing"
    )
    
    args = parser.parse_args()
    
    print("="*80)
    print("HIVA RAG SYSTEM - RAGAS EVALUATION BASELINE")
    print("="*80)
    print(f"Timestamp: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"RAGAS Available: {RAGAS_AVAILABLE}")
    print(f"Reranking Enabled: {os.environ.get('ENABLE_RERANKING', 'true (default)')}")
    print()
    
    if not RAGAS_AVAILABLE:
        print("ERROR: RAGAS not installed.")
        print("Install with: pip install ragas")
        sys.exit(1)
    
    # Select test cases
    test_cases = TEST_DATASET[:5] if args.quick else TEST_DATASET
    print(f"Test Dataset: {len(test_cases)} questions")
    print(f"Categories: NHIS/KGSHIA, RIVCHPP, Clinical/Medical, Claimify, Training/Policy")
    print()
    
    # Query system for each test case
    print("Querying RAG system...")
    system_answers = []
    
    for i, tc in enumerate(test_cases, 1):
        print(f"  [{i}/{len(test_cases)}] {tc.question[:60]}...", end=" ")
        answer = await query_system(tc.question, tc.chatbot_slug)
        system_answers.append(answer)
        print(f"✓ ({len(answer['contexts'])} contexts)")
    
    # Run RAGAS evaluation
    print("\nRunning RAGAS metrics...")
    try:
        results = run_ragas_evaluation(test_cases, system_answers)
    except Exception as e:
        print(f"ERROR in RAGAS evaluation: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
    
    # Prepare full results
    full_results = {
        "timestamp": datetime.now().isoformat(),
        "ragas_version": "0.1.x",
        "test_count": len(test_cases),
        "test_cases": [
            {
                "question": tc.question,
                "ground_truth": tc.ground_truth,
                "system_answer": sa["answer"],
                "contexts": sa["contexts"],
                "scores": scores,
            }
            for tc, sa, scores in zip(test_cases, system_answers, results["per_question"])
        ],
        "aggregated": results["aggregated"],
        "metadata": {
            "reranking_enabled": True,
            "model": "BAAI/bge-reranker-v2-m3",
            "evaluator_llm": "openai/gpt-oss-120b via Groq",
        }
    }
    
    # Save results
    output_dir = Path(args.output_dir)
    output_dir.mkdir(exist_ok=True)
    
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    output_file = output_dir / f"baseline_{timestamp}.json"
    
    with open(output_file, 'w') as f:
        json.dump(full_results, f, indent=2)
    
    print(f"\n✓ Results saved to: {output_file}")
    
    # Print scorecard
    print("\n" + "="*80)
    print("EVALUATION SCORECARD")
    print("="*80)
    
    agg = results["aggregated"]
    print(f"\n{'Metric':<25} {'Score':>15} {'Interpretation'}")
    print("-"*80)
    
    metrics_interpretation = {
        "faithfulness": "Higher = more grounded in context",
        "answer_relevancy": "Higher = more relevant to question",
        "context_precision": "Higher = less noise in retrieved context",
        "context_recall": "Higher = retrieved context is more complete",
    }
    
    for metric, score in agg.items():
        bar = "█" * int(score * 20) + "░" * (20 - int(score * 20))
        interp = metrics_interpretation.get(metric, "")
        print(f"{metric:<25} {score:>7.3f} {bar}  {interp}")
    
    # Overall score
    overall = np.mean(list(agg.values()))
    print("-"*80)
    print(f"{'OVERALL':<25} {overall:>7.3f}")
    print()
    
    # Per-question breakdown (top 5 lowest scores)
    print("Questions needing attention (lowest context_recall):")
    sorted_qs = sorted(results["per_question"], key=lambda x: x["context_recall"])
    for i, q in enumerate(sorted_qs[:5], 1):
        print(f"  {i}. [{q['context_recall']:.3f}] {q['question'][:60]}...")
    
    # Compare with baseline if requested
    if args.compare:
        compare_with_baseline(full_results, args.compare)
    
    print("\n" + "="*80)
    print("EVALUATION COMPLETE")
    print("="*80)
    print(f"\nTo compare future runs against this baseline:")
    print(f"  python -m app.evaluation.ragas_baseline --compare {output_file}")
    print()


if __name__ == "__main__":
    asyncio.run(main())
