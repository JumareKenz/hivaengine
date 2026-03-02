"""
Multi-Step Reasoning Base Agent using LangGraph.

Implements ReAct pattern (Reasoning + Acting) for complex healthcare queries:
1. Plan: Break down query into steps
2. Retrieve: Fetch evidence for each step
3. Observe: Analyze retrieved information
4. Critique: Validate evidence quality and grounding
5. Generate: Produce final answer or retry

This wraps the existing BaseAgent with structured reasoning while
preserving all safety features (grounding firewall, state isolation).
"""

from __future__ import annotations

import logging
from typing import TypedDict, Annotated, Sequence, Optional, Literal
from dataclasses import dataclass
import operator

from langgraph.graph import StateGraph, END
from langgraph.checkpoint.memory import MemorySaver

from app.agents.base import BaseAgent
from app.agents.schemas import AgentResponse, RetrievedChunk, ConfidenceLevel
from app.agents.clinical_disambiguator import disambiguator, DisambiguationResult
from app.services.llm_client import get_ollama_client
from app.services.long_term_memory import ltm
from app.services.user_profile import profile_manager

logger = logging.getLogger(__name__)


class ReasoningState(TypedDict):
    """LangGraph state for reasoning workflow."""
    query: str
    session_id: str
    user_hash: Optional[str]
    user_id: Optional[str]  # For LTM/profile lookup
    
    # Disambiguation
    disambiguation_result: Optional[DisambiguationResult]
    needs_clarification: bool
    
    # Planning
    plan: List[str]
    current_step: int
    
    # Evidence
    observations: Annotated[Sequence[str], operator.add]
    evidence: List[RetrievedChunk]
    
    # Critique
    critique: str
    critique_score: float
    
    # Output
    answer: str
    confidence: ConfidenceLevel
    is_grounded: bool
    is_refusal: bool
    refusal_reason: Optional[str]
    
    # Control
    iteration: int
    should_continue: Literal["continue", "retry", "generate", "refuse", "clarify"]


@dataclass
class ReasoningConfig:
    """Configuration for reasoning behavior."""
    max_iterations: int = 3
    min_evidence_score: float = 0.3
    min_evidence_count: int = 1
    enable_disambiguation: bool = True


class ReActAgent(BaseAgent):
    """
    Multi-step reasoning agent with LangGraph workflow.
    
    Wraps existing BaseAgent methods with structured ReAct pattern:
    - plan_step: Generate investigation plan
    - retrieve_step: Fetch evidence
    - critique_step: Validate quality
    - generate_step: Produce answer
    
    Safety features preserved:
    - Grounding firewall validation
    - State isolation
    - Evidence-based generation only
    """
    
    def __init__(self, kb_id: str, kb_name: str, config: Optional[ReasoningConfig] = None):
        super().__init__(kb_id=kb_id, kb_name=kb_name)
        self.config = config or ReasoningConfig()
        self.workflow = self._build_workflow()
        self._checkpoint_saver = MemorySaver()
    
    def _build_workflow(self) -> StateGraph:
        """Build LangGraph workflow for reasoning."""
        workflow = StateGraph(ReasoningState)
        
        # Define nodes
        workflow.add_node("disambiguate", self._disambiguate_node)
        workflow.add_node("plan", self._plan_node)
        workflow.add_node("retrieve", self._retrieve_node)
        workflow.add_node("critique", self._critique_node)
        workflow.add_node("generate", self._generate_node)
        workflow.add_node("refuse", self._refuse_node)
        workflow.add_node("clarify", self._clarify_node)
        
        # Define edges
        workflow.set_entry_point("disambiguate")
        
        # Conditional from disambiguation
        workflow.add_conditional_edges(
            "disambiguate",
            self._route_from_disambiguation,
            {
                "clarify": "clarify",  # Need user clarification
                "plan": "plan"         # Proceed with planning
            }
        )
        
        workflow.add_edge("plan", "retrieve")
        workflow.add_edge("retrieve", "critique")
        
        # Conditional edges from critique
        workflow.add_conditional_edges(
            "critique",
            self._route_from_critique,
            {
                "retry": "plan",      # Regenerate plan with critique feedback
                "generate": "generate",
                "refuse": "refuse"
            }
        )
        
        workflow.add_edge("generate", END)
        workflow.add_edge("refuse", END)
        workflow.add_edge("clarify", END)
        
        return workflow.compile(checkpointer=self._checkpoint_saver)
    
    async def _disambiguate_node(self, state: ReasoningState) -> dict:
        """Disambiguate the query before planning."""
        query = state["query"]
        
        # Get conversation history for context
        from app.services.conversation_manager import conversation_manager
        history = conversation_manager.get_messages(state["session_id"], max_messages=5)
        
        # Disambiguate
        result = await disambiguator.disambiguate(
            query=query,
            session_history=history,
            clinical_context=None  # Could extract from state if available
        )
        
        return {
            "disambiguation_result": result,
            "needs_clarification": result.needs_user_clarification,
            "query": result.clarified_query if not result.needs_user_clarification else query
        }
    
    def _route_from_disambiguation(self, state: ReasoningState) -> str:
        """Route based on disambiguation result."""
        if state.get("needs_clarification"):
            return "clarify"
        return "plan"
    
    async def _clarify_node(self, state: ReasoningState) -> dict:
        """Create clarification response."""
        result = state["disambiguation_result"]
        clarification = disambiguator.create_clarification_response(result)
        
        return {
            "answer": clarification,
            "is_refusal": True,
            "refusal_reason": "needs_clarification",
            "confidence": ConfidenceLevel.LOW
        }
    
    async def _plan_node(self, state: ReasoningState) -> dict:
        """Generate step-by-step plan to answer query."""
        logger.debug(f"Planning for query: {state['query'][:50]}...")
        
        # Check iteration limit
        if state.get("iteration", 0) >= self.config.max_iterations:
            return {
                "should_continue": "refuse",
                "refusal_reason": "Max reasoning iterations exceeded"
            }
        
        # For simple queries, skip complex planning
        classification = self.classify_query(state["query"])
        if not classification.get("needs_retrieval", True):
            return {"plan": ["respond_directly"], "current_step": 0}
        
        # Generate plan using LLM
        try:
            llm = await get_ollama_client()
            plan_prompt = f"""Break down this healthcare query into 2-4 specific investigation steps:

Query: {state['query']}
Knowledge Base: {self.kb_name}

Steps (be specific about what information to retrieve):
1."""
            
            response = await llm.generate(plan_prompt, temperature=0.1)
            steps = [s.strip().lstrip("123456789.- ") for s in response.split('\n') if s.strip()]
            steps = [s for s in steps if len(s) > 5][:4]  # Max 4 steps
            
            if not steps:
                steps = ["retrieve_relevant_information"]
            
            return {
                "plan": steps,
                "current_step": 0,
                "iteration": state.get("iteration", 0) + 1
            }
        except Exception as e:
            logger.error(f"Planning failed: {e}")
            return {
                "plan": ["retrieve_relevant_information"],
                "current_step": 0,
                "iteration": state.get("iteration", 0) + 1
            }
    
    async def _retrieve_node(self, state: ReasoningState) -> dict:
        """Execute retrieval based on current plan step."""
        logger.debug(f"Retrieving evidence for step {state.get('current_step', 0)}")
        
        # Use existing retrieve method
        try:
            chunks = await self.retrieve(state["query"], top_k=7)
            
            # Validate evidence
            is_sufficient, confidence, valid_chunks = self.validate_evidence(chunks)
            
            observations = []
            for i, chunk in enumerate(valid_chunks[:3]):
                obs = f"Source {i+1}: {chunk.content[:150]}... (score: {chunk.relevance_score:.2f})"
                observations.append(obs)
            
            return {
                "evidence": valid_chunks,
                "observations": observations,
                "confidence": confidence
            }
        except Exception as e:
            logger.error(f"Retrieval failed: {e}")
            return {
                "evidence": [],
                "observations": [f"Error retrieving: {str(e)}"],
                "confidence": ConfidenceLevel.NONE
            }
    
    async def _critique_node(self, state: ReasoningState) -> dict:
        """Critique evidence quality and decide next action."""
        evidence = state.get("evidence", [])
        confidence = state.get("confidence", ConfidenceLevel.NONE)
        iteration = state.get("iteration", 0)
        
        # No evidence found
        if not evidence:
            if iteration >= self.config.max_iterations:
                return {
                    "should_continue": "refuse",
                    "refusal_reason": "No relevant information found after multiple attempts",
                    "is_grounded": False
                }
            return {
                "should_continue": "retry",
                "critique": "No evidence found - need to reformulate query",
                "critique_score": 0.0,
                "is_grounded": False
            }
        
        # Check confidence level
        if confidence == ConfidenceLevel.NONE or confidence == ConfidenceLevel.LOW:
            if iteration >= self.config.max_iterations:
                # Last attempt - proceed with low confidence but warn
                return {
                    "should_continue": "generate",
                    "critique": "Low confidence but proceeding",
                    "critique_score": 0.3,
                    "is_grounded": True
                }
            return {
                "should_continue": "retry",
                "critique": f"Evidence confidence too low ({confidence.value}), retrying",
                "critique_score": 0.2,
                "is_grounded": False
            }
        
        # Evidence sufficient
        return {
            "should_continue": "generate",
            "critique": "Evidence sufficient for grounded response",
            "critique_score": 0.8,
            "is_grounded": True
        }
    
    def _route_from_critique(self, state: ReasoningState) -> str:
        """Determine next step based on critique."""
        return state.get("should_continue", "refuse")
    
    async def _generate_node(self, state: ReasoningState) -> dict:
        """Generate final answer using existing generate method."""
        try:
            answer = await self.generate(
                state["query"],
                state.get("evidence", []),
                state["session_id"]
            )
            
            return {
                "answer": answer,
                "is_grounded": True,
                "is_refusal": False
            }
        except Exception as e:
            logger.error(f"Generation failed: {e}")
            return {
                "should_continue": "refuse",
                "refusal_reason": f"Generation error: {str(e)}",
                "is_grounded": False,
                "is_refusal": True
            }
    
    async def _refuse_node(self, state: ReasoningState) -> dict:
        """Create refusal response."""
        refusal_reason = state.get("refusal_reason", "Unable to provide answer")
        return {
            "answer": self._create_refusal_text(refusal_reason),
            "is_grounded": True,
            "is_refusal": True,
            "refusal_reason": refusal_reason,
            "confidence": ConfidenceLevel.NONE
        }
    
    def _create_refusal_text(self, reason: str) -> str:
        """Create user-friendly refusal text."""
        return (
            f"I don't have sufficient information to answer that question accurately. "
            f"({reason})\n\n"
            f"Please contact the responsible agency for assistance with {self.kb_name}."
        )
    
    async def process(
        self,
        query: str,
        session_id: str,
        user_hash: Optional[str] = None,
        user_id: Optional[str] = None,
        **kwargs
    ) -> AgentResponse:
        """
        Main entry point with reasoning workflow.
        
        Preserves backward-compatible interface while adding
        multi-step reasoning internally.
        """
        import time
        start_time = time.time()
        
        # Handle special cases directly (greetings, thanks)
        classification = self.classify_query(query)
        if classification.get("is_greeting"):
            return self.create_greeting_response(session_id)
        if classification.get("is_thanks"):
            return self.create_thanks_response(session_id)
        if classification.get("is_ambiguous"):
            return self.create_refusal(query, session_id, "Query too ambiguous")
        
        # Inject long-term memory if user_id provided
        memory_context = ""
        if user_id:
            try:
                # Get state code from kb_id (e.g., "osun" from "osun_kb")
                state_code = self.kb_id.split('_')[0] if '_' in self.kb_id else None
                
                memories = await ltm.retrieve_relevant_memories(
                    user_id=user_id,
                    query=query,
                    state_code=state_code
                )
                if memories:
                    memory_context = "\n\nPrevious relevant context:\n" + \
                                   "\n".join([f"- {m['summary']}" for m in memories[:2]])
            except Exception as e:
                logger.warning(f"LTM retrieval failed: {e}")
        
        # Inject user profile preferences
        profile_context = ""
        if user_id:
            try:
                profile = await profile_manager.get_profile(user_id)
                profile_context = profile.to_prompt_context()
                # Update profile from this interaction
                await profile_manager.update_from_interaction(user_id, query)
            except Exception as e:
                logger.warning(f"Profile retrieval failed: {e}")
        
        # Combine context into query
        enhanced_query = query
        if memory_context:
            enhanced_query = f"{memory_context}\n\nCurrent: {enhanced_query}"
        if profile_context:
            enhanced_query = f"{profile_context}\n\n{enhanced_query}"
        
        # Initialize state
        initial_state: ReasoningState = {
            "query": enhanced_query,
            "session_id": session_id,
            "user_hash": user_hash,
            "user_id": user_id,
            "disambiguation_result": None,
            "needs_clarification": False,
            "plan": [],
            "current_step": 0,
            "observations": [],
            "evidence": [],
            "critique": "",
            "critique_score": 0.0,
            "answer": "",
            "confidence": ConfidenceLevel.NONE,
            "is_grounded": False,
            "is_refusal": False,
            "refusal_reason": None,
            "iteration": 0,
            "should_continue": "continue"
        }
        
        # Execute workflow
        try:
            result = await self.workflow.ainvoke(
                initial_state,
                config={"configurable": {"thread_id": session_id}}
            )
            
            # Build response
            processing_time = (time.time() - start_time) * 1000
            
            if result.get("is_refusal"):
                return AgentResponse(
                    answer=result["answer"],
                    session_id=session_id,
                    kb_id=self.kb_id,
                    kb_name=self.kb_name,
                    confidence=ConfidenceLevel.NONE,
                    confidence_score=0.0,
                    is_grounded=True,
                    is_refusal=True,
                    refusal_reason=result.get("refusal_reason"),
                    citations=[],
                    evidence_count=len(result.get("evidence", [])),
                    processing_time_ms=processing_time
                )
            
            evidence = result.get("evidence", [])
            citations = [chunk.to_citation() for chunk in evidence[:3]]
            
            # Store session summary in LTM for future context
            if user_id and not result.get("is_refusal"):
                try:
                    summary = f"User asked about: {query[:100]}... Response: {result['answer'][:100]}..."
                    topics = [self.kb_id]
                    state_code = self.kb_id.split('_')[0] if '_' in self.kb_id else None
                    
                    await ltm.store_session_summary(
                        user_id=user_id,
                        session_id=session_id,
                        summary=summary,
                        topics=topics,
                        state_code=state_code
                    )
                except Exception as e:
                    logger.warning(f"Failed to store LTM: {e}")
            
            return AgentResponse(
                answer=result["answer"],
                session_id=session_id,
                kb_id=self.kb_id,
                kb_name=self.kb_name,
                confidence=result.get("confidence", ConfidenceLevel.MEDIUM),
                confidence_score=result.get("critique_score", 0.5),
                is_grounded=result.get("is_grounded", True),
                is_refusal=False,
                citations=citations,
                evidence_count=len(evidence),
                processing_time_ms=processing_time
            )
            
        except Exception as e:
            logger.error(f"Reasoning workflow failed: {e}")
            # Fallback to base implementation
            return await super().process(query, session_id, **kwargs)


__all__ = ["ReActAgent", "ReasoningState", "ReasoningConfig"]
