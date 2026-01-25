"""
Customer/Beneficiary Agent for state-specific chatbots.

Handles:
- Benefits and eligibility questions
- Enrollment procedures
- Claims status
- State-specific information

CRITICAL: State Isolation
- Each agent answers ONLY from its state's KB
- Cross-state information is NEVER mixed
- Queries about other states are refused with redirect

Uses state_configs for customization when available.
"""

from __future__ import annotations

import logging
import re
from typing import Optional

from app.agents.base import BaseAgent
from app.agents.schemas import AgentResponse, ConfidenceLevel, RetrievedChunk
from app.services.conversation_manager import conversation_manager
from app.services.ollama_client import get_ollama_client
from app.state_kb.service import state_kb_service

logger = logging.getLogger(__name__)

# List of all known state identifiers for cross-state detection
KNOWN_STATES = {
    "adamawa", "fct", "abuja", "kano", "zamfara", "kogi",
    "osun", "rivers", "sokoto", "kaduna", "lagos", "oyo",
    "edo", "delta", "enugu", "anambra", "imo", "abia",
}

# State name variations for detection
STATE_ALIASES = {
    "fct": ["fct", "abuja", "federal capital"],
    "adamawa": ["adamawa", "aschema"],
    "kano": ["kano", "kschema"],
    "zamfara": ["zamfara", "zamchema"],
    "kogi": ["kogi", "kgshia"],
    "osun": ["osun", "oshia"],
    "rivers": ["rivers", "rivchpp"],
    "sokoto": ["sokoto", "sohema"],
    "kaduna": ["kaduna", "kadchma"],
}


class CustomerAgent(BaseAgent):
    """
    State-specific customer support agent.

    Provides information about:
    - Enrollment procedures
    - Benefits and coverage
    - Policy information
    - State-specific operational procedures

    CRITICAL: Enforces state isolation.
    - Only answers from this state's KB
    - Refuses queries about other states
    - Uses state config for boundaries and custom prompts
    """

    def __init__(self, kb_id: str, kb_name: str):
        super().__init__(kb_id=kb_id, kb_name=kb_name)

        # Load state config if available
        self._config = None
        try:
            from app.state_configs import load_state_config
            self._config = load_state_config(kb_id)
        except Exception as e:
            logger.debug(f"No state config for {kb_id}: {e}")

        # Apply config thresholds or use defaults
        if self._config:
            self.MIN_EVIDENCE_SCORE = self._config.min_evidence_score
            self.MIN_EVIDENCE_COUNT = self._config.min_evidence_count
        else:
            self.MIN_EVIDENCE_SCORE = 0.3
            self.MIN_EVIDENCE_COUNT = 1

    def _detect_cross_state_query(self, query: str) -> Optional[str]:
        """
        Detect if query is asking about a different state.

        Returns the other state name if detected, None otherwise.

        CRITICAL: This enforces state isolation.
        """
        query_lower = query.lower()

        for state_id, aliases in STATE_ALIASES.items():
            # Don't flag our own state
            if state_id == self.kb_id:
                continue

            for alias in aliases:
                # Check for state name mentions
                if alias in query_lower:
                    # Avoid false positives for common words
                    # e.g., "how can I register" shouldn't match "kano"
                    pattern = rf'\b{re.escape(alias)}\b'
                    if re.search(pattern, query_lower):
                        return state_id

        return None

    def _is_provider_query(self, query: str) -> bool:
        """Check if this is a provider/facility query (different domain)."""
        provider_indicators = [
            "provider portal", "claim submission", "authorization code",
            "submit claim", "facility login", "healthcare provider",
            "hospital registration", "clinic portal"
        ]
        query_lower = query.lower()
        return any(indicator in query_lower for indicator in provider_indicators)

    async def retrieve(self, query: str, top_k: int = 5) -> list[RetrievedChunk]:
        """Retrieve from state knowledge base."""
        context = await state_kb_service.retrieve_async(
            kb_id=self.kb_id,
            query=query,
            k=max(top_k, 5),
            use_cache=True,
        )

        if not context:
            return []

        # Parse context into chunks
        chunks = self._parse_context(context, query)
        return chunks

    def _parse_context(self, context: str, query: str) -> list[RetrievedChunk]:
        """Parse raw context into scored chunks."""
        if not context:
            return []

        # Split by double newlines
        sections = re.split(r'\n\n+', context)
        chunks = []

        query_terms = set(query.lower().split())

        for section in sections:
            section = section.strip()
            if len(section) < 30:
                continue

            # Estimate relevance by term overlap
            section_lower = section.lower()
            matching = sum(1 for t in query_terms if t in section_lower)
            relevance = min(matching / max(len(query_terms), 1), 1.0)

            # Boost for key terms
            boost_terms = ["enroll", "benefit", "eligible", "cover", "claim", "register", "apply"]
            if any(t in section_lower for t in boost_terms):
                relevance = min(relevance + 0.15, 1.0)

            chunks.append(RetrievedChunk(
                content=section,
                source=f"{self.kb_name} Knowledge Base",
                relevance_score=relevance,
            ))

        chunks.sort(key=lambda c: c.relevance_score, reverse=True)
        return chunks[:5]

    async def generate(
        self,
        query: str,
        evidence: list[RetrievedChunk],
        session_id: str,
    ) -> str:
        """Generate customer support response with state-specific context."""
        evidence_text = "\n\n".join([
            f"[Info {i+1}]: {chunk.content}"
            for i, chunk in enumerate(evidence)
        ])

        # Build state-specific system prompt
        custom_instructions = ""
        if self._config and self._config.custom_instructions:
            custom_instructions = f"\n\nSTATE-SPECIFIC INSTRUCTIONS:\n{self._config.custom_instructions}"

        allowed_topics = ""
        if self._config and self._config.allowed_topics:
            topics = ", ".join(self._config.allowed_topics)
            allowed_topics = f"\n\nALLOWED TOPICS: {topics}. Stay within these topics."

        state_context = f"STATE: {self.kb_name}"

        system_prompt = f"""You are HIVA, a helpful customer support assistant for {self.kb_name}.

{state_context}

GUIDELINES:
1. Answer based ONLY on the information provided below from the {self.kb_name} knowledge base.
2. Be friendly, clear, and helpful. You are HIVA.
3. If information is not available, say "I don't have that information for {self.kb_name}. Please contact {self._config.contact_info if self._config and self._config.contact_info else 'the responsible agency'}."
4. Do not make up information about benefits, eligibility, or procedures.
5. Use simple, easy-to-understand language.
6. DO NOT include citations, source references, or "[Info 1]" markers in your response.
7. Just provide the information directly and naturally.
8. NEVER provide information about other states - only {self.kb_name}.
{custom_instructions}
{allowed_topics}

AVAILABLE INFORMATION FOR {self.kb_name.upper()}:
---
{evidence_text}
---

Provide a helpful, accurate response. Do not cite sources in your answer."""

        history = conversation_manager.get_messages(session_id=session_id, max_messages=3)

        ollama_client = await get_ollama_client()
        messages = history + [{"role": "user", "content": query}]

        answer = await ollama_client.chat(
            messages=messages,
            context=system_prompt,
            kb_id=self.kb_id,
        )

        # Clean up
        answer = self._clean_response(answer)

        # Store conversation
        conversation_manager.add_message(session_id, "user", query, kb_id=self.kb_id)
        conversation_manager.add_message(session_id, "assistant", answer, kb_id=self.kb_id)

        return answer

    def _clean_response(self, answer: str) -> str:
        """Clean up response formatting."""
        # Remove markdown
        answer = re.sub(r'\*\*([^*]+)\*\*', r'\1', answer)
        answer = re.sub(r'\*([^*]+)\*', r'\1', answer)
        # Remove source references
        answer = re.sub(r'\[Info \d+\]', '', answer)
        answer = re.sub(r'\s+', ' ', answer)
        return answer.strip()

    def create_greeting_response(self, session_id: str) -> AgentResponse:
        """State-specific greeting with HIVA branding."""
        if self._config and self._config.greeting_message:
            # Inject HIVA name into config greeting if not present
            greeting = self._config.greeting_message
            if "HIVA" not in greeting:
                greeting = greeting.replace("Hello!", "Hello! I'm HIVA.", 1)
                if "Hello! I'm HIVA." not in greeting:
                    greeting = "Hello! I'm HIVA. " + greeting
        else:
            greeting = (
                f"Hello! I'm HIVA, and I'm here to help you with {self.kb_name}. I can assist you with:\n\n"
                "- Enrollment procedures and requirements\n"
                "- Benefits and coverage information\n"
                "- Policy guidelines\n"
                "- General questions about the scheme\n\n"
                "How can I assist you today?"
            )

        return AgentResponse(
            answer=greeting,
            session_id=session_id,
            kb_id=self.kb_id,
            kb_name=self.kb_name,
            confidence=ConfidenceLevel.HIGH,
            confidence_score=1.0,
            is_grounded=True,
            is_refusal=False,
        )

    def create_refusal(
        self,
        query: str,
        session_id: str,
        reason: str = "Information not available",
    ) -> AgentResponse:
        """State-specific refusal."""
        if self._config and self._config.contact_info:
            answer = f"I don't have that information for {self.kb_name}. Please contact {self._config.contact_info} for assistance."
        else:
            answer = f"I don't have that information for {self.kb_name}. Please contact the responsible agency for assistance."

        return AgentResponse(
            answer=answer,
            session_id=session_id,
            kb_id=self.kb_id,
            kb_name=self.kb_name,
            confidence=ConfidenceLevel.NONE,
            confidence_score=0.0,
            is_grounded=True,
            is_refusal=True,
            refusal_reason=reason,
            citations=[],
            evidence_count=0,
        )

    def _create_cross_state_refusal(
        self,
        query: str,
        session_id: str,
        other_state: str,
    ) -> AgentResponse:
        """Refuse cross-state query with redirect."""
        answer = (
            f"I'm the assistant for {self.kb_name} and can only answer questions about "
            f"{self.kb_name}.\n\n"
            f"For questions about {other_state.title()} State, please use the "
            f"{other_state.title()} State chatbot or contact their health insurance agency."
        )

        return AgentResponse(
            answer=answer,
            session_id=session_id,
            kb_id=self.kb_id,
            kb_name=self.kb_name,
            confidence=ConfidenceLevel.HIGH,
            confidence_score=1.0,
            is_grounded=True,
            is_refusal=True,
            refusal_reason=f"Cross-state query detected: {other_state}",
            citations=[],
            evidence_count=0,
        )

    def _create_provider_redirect(
        self,
        query: str,
        session_id: str,
    ) -> AgentResponse:
        """Redirect provider queries to provider portal."""
        answer = (
            "This appears to be a question for healthcare providers about the provider portal "
            "or claims submission.\n\n"
            "As a customer support assistant, I help with:\n"
            "- Enrollment and registration\n"
            "- Benefits and coverage questions\n"
            "- Eligibility information\n\n"
            "For provider portal support, please use the Provider chatbot or contact ICT support."
        )

        return AgentResponse(
            answer=answer,
            session_id=session_id,
            kb_id=self.kb_id,
            kb_name=self.kb_name,
            confidence=ConfidenceLevel.HIGH,
            confidence_score=1.0,
            is_grounded=True,
            is_refusal=True,
            refusal_reason="Provider query detected",
            citations=[],
            evidence_count=0,
        )

    async def process(
        self,
        query: str,
        session_id: str,
        top_k: int = 5,
    ) -> AgentResponse:
        """
        Main entry point with state isolation enforcement.

        CRITICAL CHECKS:
        1. Cross-state query detection -> refuse with redirect
        2. Provider query detection -> refuse with redirect
        3. Standard processing for valid queries
        """
        query = (query or "").strip()
        if not query:
            return self.create_refusal(query, session_id, "Empty query")

        # Check for cross-state queries (STATE ISOLATION)
        other_state = self._detect_cross_state_query(query)
        if other_state:
            logger.info(f"Cross-state query detected: {other_state} (current: {self.kb_id})")
            return self._create_cross_state_refusal(query, session_id, other_state)

        # Check for provider queries (wrong domain)
        if self._is_provider_query(query):
            logger.info(f"Provider query detected on customer agent: {query[:50]}...")
            return self._create_provider_redirect(query, session_id)

        # Standard processing
        return await super().process(query, session_id, top_k)


# Cache for agent instances
_customer_agents: dict[str, CustomerAgent] = {}


def get_customer_agent(kb_id: str, kb_name: str) -> CustomerAgent:
    """Get or create a customer agent for a state."""
    if kb_id not in _customer_agents:
        _customer_agents[kb_id] = CustomerAgent(kb_id=kb_id, kb_name=kb_name)
    return _customer_agents[kb_id]


def clear_agent_cache():
    """Clear the agent cache (useful for testing)."""
    global _customer_agents
    _customer_agents = {}
