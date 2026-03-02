"""
Conversation history and context management — Redis-backed with in-memory fallback.

Conversations are persisted in Redis with tenant-prefixed keys so they survive
service restarts.  Branch and KB context (set once at startup) stays in-memory.
"""
from typing import List, Dict, Optional, Any
from datetime import datetime, timedelta
import json
from collections import defaultdict
import logging
import os

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Redis helper — lazy singleton
# ---------------------------------------------------------------------------
_redis_client = None
_redis_available: Optional[bool] = None


def _get_redis():
    """Return a Redis client (or None when unavailable)."""
    global _redis_client, _redis_available
    if _redis_available is False:
        return None
    if _redis_client is not None:
        return _redis_client
    try:
        import redis as _redis_mod
        url = os.getenv("REDIS_URL", "redis://localhost:6379/3")
        _redis_client = _redis_mod.Redis.from_url(
            url, decode_responses=True, socket_connect_timeout=2
        )
        _redis_client.ping()
        _redis_available = True
        logger.info("Conversation persistence: Redis connected (%s)", url)
        return _redis_client
    except Exception as exc:
        _redis_available = False
        logger.warning("Conversation persistence: Redis unavailable (%s), using in-memory fallback", exc)
        return None


def _conv_key(session_id: str) -> str:
    return f"conversation:{session_id}"


class ConversationManager:
    """Manages conversation history and context for intelligent responses"""

    def __init__(self, max_history: int = 10, ttl_hours: int = 24):
        self.max_history = max_history
        self.ttl = timedelta(hours=ttl_hours)
        self._ttl_seconds = int(self.ttl.total_seconds())
        # In-memory fallback (also used for branch/KB context which is static)
        self._conversations: Dict[str, List[Dict]] = defaultdict(list)
        self._timestamps: Dict[str, datetime] = {}
        self._branch_context: Dict[str, Dict] = {}
        self._kb_context: Dict[str, Dict] = {}

    # ------------------------------------------------------------------
    # Internal persistence helpers
    # ------------------------------------------------------------------
    def _load(self, session_id: str) -> List[Dict]:
        """Load conversation from Redis, falling back to in-memory."""
        r = _get_redis()
        if r is not None:
            try:
                raw = r.get(_conv_key(session_id))
                if raw:
                    return json.loads(raw)
                return []
            except Exception as exc:
                logger.debug("Redis read error for %s: %s", session_id, exc)
        return list(self._conversations.get(session_id, []))

    def _save(self, session_id: str, messages: List[Dict]):
        """Persist conversation to Redis (and keep in-memory copy)."""
        self._conversations[session_id] = messages
        self._timestamps[session_id] = datetime.now()
        r = _get_redis()
        if r is not None:
            try:
                r.setex(_conv_key(session_id), self._ttl_seconds, json.dumps(messages))
            except Exception as exc:
                logger.debug("Redis write error for %s: %s", session_id, exc)

    def _has_session(self, session_id: str) -> bool:
        r = _get_redis()
        if r is not None:
            try:
                return r.exists(_conv_key(session_id)) > 0
            except Exception:
                pass
        return session_id in self._conversations

    # ------------------------------------------------------------------
    # Public API — identical signatures to original in-memory version
    # ------------------------------------------------------------------
    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        branch_id: Optional[str] = None,
        kb_id: Optional[str] = None,
        metadata: Optional[Dict] = None,
    ):
        """Add a message to conversation history"""
        self._cleanup_old_conversations()

        message = {
            "role": role,
            "content": content,
            "timestamp": datetime.now().isoformat(),
            "metadata": metadata or {},
        }

        if branch_id:
            message["metadata"]["branch_id"] = branch_id
        if kb_id:
            message["metadata"]["kb_id"] = kb_id

        messages = self._load(session_id)
        messages.append(message)

        # Limit history size
        if len(messages) > self.max_history * 2:
            messages = messages[-self.max_history:]

        self._save(session_id, messages)

    def get_last_query_results(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Get the last query's SQL and results from conversation history."""
        messages = self._load(session_id)
        if not messages:
            logger.debug("No conversation history for session: %s", session_id)
            return None

        for msg in reversed(messages):
            if msg.get("role") == "assistant":
                meta = msg.get("metadata", {})
                sql = meta.get("sql")
                results = meta.get("results") or meta.get("data")
                if sql and results:
                    return {
                        "sql": sql,
                        "results": results if isinstance(results, list) else [],
                        "query": meta.get("query", ""),
                        "analytical_summary": meta.get("analytical_summary", ""),
                        "row_count": meta.get("row_count", len(results) if isinstance(results, list) else 0),
                    }

        logger.debug("No previous query results found for session: %s", session_id)
        return None

    def get_messages(
        self,
        session_id: str,
        include_system: bool = True,
        max_messages: Optional[int] = None,
    ) -> List[Dict[str, str]]:
        """Get conversation messages formatted for LLM"""
        messages = self._load(session_id)
        if not messages:
            return []

        if max_messages:
            messages = messages[-max_messages:]

        formatted = []
        for msg in messages:
            formatted_msg = {"role": msg["role"], "content": msg["content"]}
            if msg.get("metadata"):
                formatted_msg["metadata"] = msg["metadata"]
            formatted.append(formatted_msg)
        return formatted

    def get_branch_context(self, branch_id: str) -> Dict:
        return self._branch_context.get(branch_id, {})

    def set_branch_context(self, branch_id: str, context: Dict):
        self._branch_context[branch_id] = context

    def get_kb_context(self, kb_id: str) -> Dict:
        return self._kb_context.get(kb_id, {})

    def set_kb_context(self, kb_id: str, context: Dict):
        self._kb_context[kb_id] = context

    def get_conversation_summary(self, session_id: str) -> str:
        """Generate a comprehensive summary of the conversation for context awareness"""
        messages = self._load(session_id)
        if len(messages) < 2:
            return ""

        recent_messages = messages[-6:]
        user_queries = [m["content"] for m in recent_messages if m["role"] == "user"]

        branch_mentioned = None
        kb_mentioned = None
        for msg in recent_messages:
            branch = msg.get("metadata", {}).get("branch_id")
            if branch:
                branch_mentioned = branch
                break
            kb = msg.get("metadata", {}).get("kb_id")
            if kb:
                kb_mentioned = kb
                break

        summary_parts = []
        if branch_mentioned:
            summary_parts.append(f"Current conversation is about the {branch_mentioned.upper()} branch.")
        if kb_mentioned:
            summary_parts.append(f"Current conversation is using the {kb_mentioned.upper()} knowledge base.")

        if len(user_queries) > 1:
            summary_parts.append(f"Previous questions: {'; '.join(user_queries[:-1][-2:])}")
            summary_parts.append(f"Current question: {user_queries[-1]}")
        elif user_queries:
            summary_parts.append(f"User is asking: {user_queries[0]}")

        if len(user_queries) > 1:
            current_query = user_queries[-1].lower()
            follow_up_indicators = ["continue", "more", "also", "and", "what about", "how about", "tell me more", "what else"]
            if any(indicator in current_query for indicator in follow_up_indicators) or len(current_query.split()) < 5:
                summary_parts.append("This appears to be a follow-up question. Use the previous conversation context to provide a complete answer.")

        return " ".join(summary_parts) if summary_parts else ""

    def clear_conversation(self, session_id: str):
        """Clear conversation history for a session"""
        self._conversations.pop(session_id, None)
        self._timestamps.pop(session_id, None)
        r = _get_redis()
        if r is not None:
            try:
                r.delete(_conv_key(session_id))
            except Exception:
                pass

    def _cleanup_old_conversations(self):
        """Remove expired in-memory conversations (Redis handles its own TTL)."""
        now = datetime.now()
        expired = [
            sid for sid, ts in self._timestamps.items()
            if now - ts > self.ttl
        ]
        for sid in expired:
            self._conversations.pop(sid, None)
            self._timestamps.pop(sid, None)

    def reformulate_query(self, session_id: str, current_query: str) -> str:
        """Reformulate a query using conversation context for better retrieval."""
        messages = self._load(session_id)
        if len(messages) < 2:
            return current_query

        follow_up_indicators = [
            "what about", "how about", "tell me more", "what else",
            "also", "and", "continue", "more", "that", "this", "it",
        ]

        query_lower = current_query.lower()
        is_follow_up = any(ind in query_lower for ind in follow_up_indicators) or len(current_query.split()) < 5

        if not is_follow_up:
            return current_query

        recent_messages = messages[-4:]
        context_parts = []
        for msg in recent_messages:
            if msg.get("role") == "user":
                prev = msg.get("content", "")
                if prev and prev != current_query:
                    context_parts.append(f"Previous question: {prev}")
            elif msg.get("role") == "assistant":
                prev = msg.get("content", "")[:150]
                if prev:
                    context_parts.append(f"Previous answer context: {prev}...")

        if context_parts:
            context_str = " | ".join(context_parts)
            reformulated = f"{current_query} (Context: {context_str})"
            logger.debug("Query reformulated: '%s' -> '%s...'", current_query, reformulated[:100])
            return reformulated

        return current_query

    def get_context_for_llm(
        self,
        session_id: str,
        branch_id: Optional[str] = None,
        rag_context: Optional[str] = None,
        kb_id: Optional[str] = None,
        current_query: Optional[str] = None,
    ) -> str:
        """Build comprehensive context string for LLM."""
        context_parts = []

        if branch_id:
            branch_ctx = self.get_branch_context(branch_id)
            if branch_ctx:
                context_parts.append(f"=== BRANCH: {branch_id.upper()} ===\nBranch Information: {json.dumps(branch_ctx, indent=2)}\n")

        if kb_id:
            kb_ctx = self.get_kb_context(kb_id)
            if kb_ctx:
                context_parts.append(f"=== KNOWLEDGE BASE: {kb_id.upper()} ===\nKB Information: {json.dumps(kb_ctx, indent=2)}\n")

        if rag_context:
            anti_hallucination_instruction = """
CRITICAL RESPONSE GUIDELINES:

1. BE POLITE, FRIENDLY, AND CONVERSATIONAL:
   - Use warm, welcoming language
   - Be helpful and empathetic
   - Use phrases like "I'd be happy to help", "Let me assist you with that", "I'm here to help"
   - Maintain a professional yet friendly tone throughout

2. ANSWER CONFIDENTLY when information is in the knowledge base below. Use the information directly and naturally.

3. DO NOT include in your response:
   - Source citations, references, or attributions (e.g., "According to...", "The document states...", "As mentioned in...")
   - File names, document titles, or page numbers
   - Technical metadata or markers
   - Phrases like "based on the knowledge base" or "according to the documents"
   - Brackets, parentheses, or special formatting indicating sources
   - Lists of references or citations

4. WRITE NATURALLY as if you are a knowledgeable, friendly assistant providing information directly.

5. ONLY say "I don't have that information" if the knowledge base truly does not contain relevant information about the question. When you don't have information, politely suggest contacting the Agency directly.

6. For questions, provide clear, direct answers using the information from the knowledge base. Be confident and helpful.

7. DO NOT make up information, but DO use the information that IS available confidently.

8. HANDLE SPECIAL QUERIES:
   - Greetings (hi, hello, hey, yo): Respond warmly and explain what information you can help with
   - Thank you: Acknowledge graciously and offer further assistance
   - Please/Help: Be extra helpful and supportive
   - Satisfaction check: If user says "no" or "not satisfied", ask how you can help better

YOUR RESPONSE STYLE:
- Polite, friendly, and conversational
- Warm and welcoming
- Direct, confident, and helpful
- Natural conversational tone
- No citations or references
- Focus on answering the user's question clearly
"""
            if kb_id:
                context_parts.append(f"{anti_hallucination_instruction}\n=== KNOWLEDGE BASE FOR {kb_id.upper()} ===\n{rag_context}\n=== END OF {kb_id.upper()} KNOWLEDGE BASE ===")
            elif branch_id:
                context_parts.append(f"{anti_hallucination_instruction}\n=== KNOWLEDGE BASE FOR {branch_id.upper()} BRANCH ===\n{rag_context}\n=== END OF {branch_id.upper()} KNOWLEDGE BASE ===")
            else:
                context_parts.append(f"{anti_hallucination_instruction}\n=== KNOWLEDGE BASE ===\n{rag_context}\n=== END OF KNOWLEDGE BASE ===")

        summary = self.get_conversation_summary(session_id)
        if summary:
            context_parts.append(f"=== CONVERSATION CONTEXT ===\n{summary}\n=== END OF CONVERSATION CONTEXT ===")

        messages = self._load(session_id)
        if len(messages) > 2:
            recent = messages[-4:]
            if recent:
                context_parts.append("=== RECENT CONVERSATION HISTORY ===\n")
                for msg in recent:
                    role = msg.get("role", "unknown")
                    content = msg.get("content", "")
                    if len(content) > 300:
                        truncated = content[:200] + "... [truncated] ..." + content[-50:]
                    else:
                        truncated = content
                    if role == "user":
                        context_parts.append(f"User: {truncated}")
                    elif role == "assistant":
                        context_parts.append(f"Assistant: {truncated}")
                context_parts.append("=== END OF CONVERSATION HISTORY ===\n")

        if current_query and len(messages) > 2:
            context_parts.append(
                "=== INSTRUCTIONS ===\n"
                "This is part of an ongoing conversation. Use the conversation history "
                "to provide context-aware responses. If the user's question is a follow-up, "
                "reference the previous conversation naturally.\n"
                "=== END OF INSTRUCTIONS ===\n"
            )

        return "\n\n".join(context_parts) if context_parts else None


# Global conversation manager instance
conversation_manager = ConversationManager()
