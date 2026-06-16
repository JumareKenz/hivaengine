"""
Guided Onboarding Wizard — domain-agnostic conversational interface.

Guides any org admin through validating auto-generated semantic mappings,
building a Business Glossary, and generating few-shot examples.

The wizard learns what the org does from the admin in context_gathering phase.
No domain assumptions are ever baked in — the system prompt is built fresh
from the current session state on every turn.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.services.schema_sage.models import WizardMessage, WizardResponse

logger = logging.getLogger("hiva.sage.wizard")

# Phase sequence
_PHASES = [
    "context_gathering",
    "table_review",
    "column_review",
    "glossary_build",
    "example_generation",
    "complete",
]

_PHASE_GREETING: Dict[str, str] = {
    "context_gathering": (
        "Welcome! I'm going to help you set up the semantic layer for this database connection, "
        "so that natural language queries can be accurately translated into SQL.\n\n"
        "To get started: could you briefly describe what your organization does and "
        "what kinds of questions you most often need to answer from this database?"
    ),
    "table_review": (
        "Thank you — that context is really helpful. "
        "Now I'd like to review the tables I found in your database. "
        "I'll show you each one with the label I've given it and ask if it's accurate."
    ),
    "column_review": (
        "Great — now I need your help with some columns that I'm less certain about. "
        "These have unusual names or coded values that I couldn't interpret confidently."
    ),
    "glossary_build": (
        "Excellent! Now let's build a business glossary. "
        "Are there any metrics, concepts, or terms your organization uses that I should know about? "
        "For example, a key performance indicator, a specific way you define something, "
        "or a term that might not match standard terminology."
    ),
    "example_generation": (
        "Almost done! I'll now generate some example queries tailored to your schema. "
        "This helps me understand your database better and improves query accuracy."
    ),
}


async def _load_session(session_id: str, platform_pool) -> Optional[Dict[str, Any]]:
    try:
        async with platform_pool.acquire() as db:
            row = await db.fetchrow(
                "SELECT * FROM sage_onboarding_sessions WHERE id = $1",
                session_id,
            )
        return dict(row) if row else None
    except Exception as exc:
        logger.warning("Session load failed: %s", exc)
        return None


async def _save_session(session: Dict[str, Any], platform_pool) -> None:
    try:
        msgs = json.dumps(session.get("messages") or [])
        now = datetime.now(timezone.utc)
        async with platform_pool.acquire() as db:
            await db.execute(
                """
                UPDATE sage_onboarding_sessions SET
                    status = $2,
                    current_phase = $3,
                    current_item_index = $4,
                    context_summary = $5,
                    messages = $6::jsonb,
                    items_reviewed = $7,
                    items_total = $8,
                    updated_at = $9,
                    completed_at = $10
                WHERE id = $1
                """,
                session["id"],
                session.get("status", "in_progress"),
                session.get("current_phase", "context_gathering"),
                session.get("current_item_index", 0),
                session.get("context_summary"),
                msgs,
                session.get("items_reviewed", 0),
                session.get("items_total", 0),
                now,
                session.get("completed_at"),
            )
    except Exception as exc:
        logger.warning("Session save failed: %s", exc)


async def _count_review_items(connection_id: str, platform_pool) -> Tuple[int, int]:
    """Returns (tables_needing_review, columns_needing_review)."""
    try:
        async with platform_pool.acquire() as db:
            tbl_count = await db.fetchval(
                "SELECT COUNT(*) FROM sage_semantic_mappings "
                "WHERE connection_id = $1 AND onboarding_status = 'auto_mapped'",
                connection_id,
            )
            col_count = await db.fetchval(
                "SELECT COUNT(*) FROM sage_column_mappings "
                "WHERE connection_id = $1 AND needs_review = TRUE",
                connection_id,
            )
        return int(tbl_count or 0), int(col_count or 0)
    except Exception:
        return 0, 0


async def _get_next_review_table(
    connection_id: str,
    offset: int,
    platform_pool,
) -> Optional[Dict[str, Any]]:
    """Get the next table to review (by confidence ASC — lowest confidence first)."""
    try:
        async with platform_pool.acquire() as db:
            row = await db.fetchrow(
                """
                SELECT sm.physical_table, sm.logical_entity, sm.description, sm.id
                FROM sage_semantic_mappings sm
                WHERE sm.connection_id = $1 AND sm.onboarding_status = 'auto_mapped'
                ORDER BY (
                    SELECT AVG(cm.confidence_score)
                    FROM sage_column_mappings cm WHERE cm.mapping_id = sm.id
                ) ASC NULLS FIRST
                OFFSET $2 LIMIT 1
                """,
                connection_id, offset,
            )
        return dict(row) if row else None
    except Exception as exc:
        logger.debug("Next review table fetch failed: %s", exc)
        return None


async def _get_next_review_column(
    connection_id: str,
    offset: int,
    platform_pool,
) -> Optional[Dict[str, Any]]:
    """Get the next column needing review."""
    try:
        async with platform_pool.acquire() as db:
            row = await db.fetchrow(
                """
                SELECT cm.id, cm.physical_column, cm.logical_name, cm.data_type,
                       cm.confidence_score, sm.physical_table, sm.logical_entity
                FROM sage_column_mappings cm
                JOIN sage_semantic_mappings sm ON sm.id = cm.mapping_id
                WHERE cm.connection_id = $1 AND cm.needs_review = TRUE
                ORDER BY cm.confidence_score ASC
                OFFSET $2 LIMIT 1
                """,
                connection_id, offset,
            )
        return dict(row) if row else None
    except Exception:
        return None


async def _build_wizard_prompt(session: Dict[str, Any], context: str) -> str:
    """Build the per-turn Groq system prompt."""
    phase = session.get("current_phase", "context_gathering")
    org_context = session.get("context_summary") or "(not yet provided)"

    return (
        f"You are a guided database onboarding assistant. "
        f"You are helping an organization's administrator validate semantic mappings for their database.\n\n"
        f"Organization context: {org_context}\n"
        f"Current phase: {phase}\n\n"
        f"Context for this turn:\n{context}\n\n"
        "Instructions:\n"
        "- Be conversational, helpful, and concise.\n"
        "- Accept corrections graciously and confirm you've understood.\n"
        "- Ask only ONE question per response.\n"
        "- Do NOT assume any domain, industry, or geography.\n"
        "- If the admin provides a correction, acknowledge it clearly.\n"
        "- When presenting a mapping for review, describe it in plain language.\n"
        "- Respond in plain text (no markdown)."
    )


async def _call_wizard_groq(
    session: Dict[str, Any],
    turn_context: str,
    user_message: str,
) -> str:
    """Run a wizard conversation turn through Groq."""
    from app.services.groq_client import groq_client

    system_prompt = await _build_wizard_prompt(session, turn_context)
    messages_raw = session.get("messages") or []
    if isinstance(messages_raw, str):
        import json as _json
        messages_raw = _json.loads(messages_raw)
    messages_raw = [m for m in messages_raw if isinstance(m, dict)]

    # Build conversation history (last 6 turns to stay within token limits)
    recent = messages_raw[-12:] if len(messages_raw) > 12 else messages_raw

    # Reconstruct multi-turn prompt
    history_text = ""
    for msg in recent:
        role = msg.get("role", "user")
        content = msg.get("content", "")
        prefix = "Admin" if role == "user" else "Assistant"
        history_text += f"{prefix}: {content}\n"

    prompt = history_text + f"Admin: {user_message}"

    try:
        response = await groq_client.generate(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=0.3,
            max_tokens=600,
        )
        return response.strip()
    except Exception as exc:
        logger.warning("Wizard Groq call failed: %s", exc)
        return "I'm sorry, I had trouble processing that. Could you please repeat?"


async def _apply_table_correction(
    connection_id: str,
    physical_table: str,
    admin_response: str,
    session: Dict[str, Any],
    platform_pool,
) -> None:
    """Parse admin response and update table mapping if corrected."""
    from app.services.groq_client import groq_client

    # Ask Groq to extract any corrections from the admin's response
    extract_prompt = (
        f"Admin response: '{admin_response}'\n"
        f"Current table label: '{physical_table}'\n\n"
        "If the admin provided a correction to the table label or description, "
        "extract it. Return JSON: {\"corrected_label\": \"...\", \"corrected_description\": \"...\"} "
        "or {\"corrected_label\": null, \"corrected_description\": null} if no correction.\n"
        "Return ONLY the JSON."
    )
    try:
        raw = await groq_client.generate(
            prompt=extract_prompt,
            system_prompt="Extract corrections from admin responses. Return only JSON.",
            temperature=0.0,
            max_tokens=200,
        )
        import re
        clean = re.sub(r"```(?:json)?", "", raw).strip().strip("`")
        data = json.loads(clean)
        new_label = data.get("corrected_label")
        new_desc = data.get("corrected_description")

        if new_label or new_desc:
            async with platform_pool.acquire() as db:
                if new_label:
                    await db.execute(
                        "UPDATE sage_semantic_mappings SET logical_entity = $1, updated_at = NOW() "
                        "WHERE connection_id = $2 AND physical_table = $3",
                        new_label, connection_id, physical_table,
                    )
                if new_desc:
                    await db.execute(
                        "UPDATE sage_semantic_mappings SET description = $1, updated_at = NOW() "
                        "WHERE connection_id = $2 AND physical_table = $3",
                        new_desc, connection_id, physical_table,
                    )
    except Exception as exc:
        logger.debug("Table correction extraction failed: %s", exc)


async def _mark_table_reviewed(
    connection_id: str,
    physical_table: str,
    platform_pool,
) -> None:
    try:
        async with platform_pool.acquire() as db:
            await db.execute(
                "UPDATE sage_semantic_mappings SET onboarding_status = 'wizard_complete', "
                "updated_at = NOW() WHERE connection_id = $1 AND physical_table = $2",
                connection_id, physical_table,
            )
    except Exception:
        pass


async def _apply_column_correction(
    column_id: str,
    admin_response: str,
    platform_pool,
) -> None:
    """Parse and apply a column correction from admin response."""
    from app.services.groq_client import groq_client

    extract_prompt = (
        f"Admin response: '{admin_response}'\n\n"
        "Extract any column label correction or description. "
        "Return JSON: {\"business_label\": \"...\", \"description\": \"...\", \"is_pii\": null_or_bool} "
        "or all nulls if no correction.\n"
        "Return ONLY the JSON."
    )
    try:
        raw = await groq_client.generate(
            prompt=extract_prompt,
            system_prompt="Extract column corrections. Return only JSON.",
            temperature=0.0,
            max_tokens=200,
        )
        import re
        clean = re.sub(r"```(?:json)?", "", raw).strip().strip("`")
        data = json.loads(clean)

        updates = []
        params = [column_id]
        if data.get("business_label"):
            updates.append(f"business_label = ${len(params)+1}")
            params.append(data["business_label"])
        if data.get("description"):
            updates.append(f"description = ${len(params)+1}")
            params.append(data["description"])
        if data.get("is_pii") is not None:
            updates.append(f"is_pii = ${len(params)+1}")
            params.append(bool(data["is_pii"]))

        if updates:
            updates.append("needs_review = FALSE")
            updates.append("updated_at = NOW()")
            sql = f"UPDATE sage_column_mappings SET {', '.join(updates)} WHERE id = $1"
            async with platform_pool.acquire() as db:
                await db.execute(sql, *params)
    except Exception as exc:
        logger.debug("Column correction application failed: %s", exc)


async def start_session(
    connection_id: str,
    org_id: str,
    platform_pool,
) -> Dict[str, Any]:
    """
    Create or resume a wizard session.
    Returns {session_id, message, phase, items_total, progress_pct}.
    """
    # Check for existing session
    try:
        async with platform_pool.acquire() as db:
            existing = await db.fetchrow(
                "SELECT * FROM sage_onboarding_sessions WHERE connection_id = $1",
                connection_id,
            )
    except Exception:
        existing = None

    if existing and existing["status"] == "in_progress":
        session = dict(existing)
        message = (
            f"Welcome back! We left off in the {session['current_phase'].replace('_', ' ')} phase. "
            "Let's pick up where we left off."
        )
        return {
            "session_id": str(session["id"]),
            "message": message,
            "phase": session["current_phase"],
            "items_total": session["items_total"],
            "progress_pct": _progress(session),
        }

    # Count items to review
    tbl_count, col_count = await _count_review_items(connection_id, platform_pool)
    items_total = tbl_count + col_count + 2  # +2 for glossary + examples phases

    # Create new session
    session_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    try:
        async with platform_pool.acquire() as db:
            await db.execute(
                """
                INSERT INTO sage_onboarding_sessions
                    (id, connection_id, org_id, status, current_phase,
                     current_item_index, items_total, messages, started_at, updated_at)
                VALUES ($1,$2,$3,'in_progress','context_gathering',0,$4,'[]'::jsonb,$5,$5)
                ON CONFLICT (connection_id) DO UPDATE SET
                    status = 'in_progress',
                    current_phase = 'context_gathering',
                    current_item_index = 0,
                    items_total = EXCLUDED.items_total,
                    messages = '[]'::jsonb,
                    updated_at = NOW()
                RETURNING id
                """,
                session_id, connection_id, org_id, items_total, now,
            )
    except Exception as exc:
        logger.error("Session creation failed: %s", exc)
        raise

    return {
        "session_id": session_id,
        "message": _PHASE_GREETING["context_gathering"],
        "phase": "context_gathering",
        "items_total": items_total,
        "progress_pct": 0.0,
    }


def _progress(session: Dict[str, Any]) -> float:
    total = session.get("items_total") or 1
    reviewed = session.get("items_reviewed") or 0
    return round(min(100.0, (reviewed / total) * 100), 1)


async def send_message(
    session_id: str,
    user_message: str,
    platform_pool,
) -> WizardResponse:
    """
    Process one wizard turn.
    Dispatches to the appropriate phase handler.
    """
    session = await _load_session(session_id, platform_pool)
    if not session:
        raise ValueError(f"Session {session_id} not found")

    if session.get("status") == "complete":
        return WizardResponse(
            response="This onboarding session is already complete.",
            phase="complete",
            current_item_index=session.get("current_item_index", 0),
            items_reviewed=session.get("items_reviewed", 0),
            items_total=session.get("items_total", 0),
            progress_pct=100.0,
            session_complete=True,
        )

    # Append user message to history
    # asyncpg may return jsonb as a raw string rather than a parsed object
    _raw_msgs = session.get("messages") or []
    if isinstance(_raw_msgs, str):
        import json as _json
        _raw_msgs = _json.loads(_raw_msgs)
    messages: List[Dict] = [m for m in _raw_msgs if isinstance(m, dict)]
    messages.append({"role": "user", "content": user_message})
    session["messages"] = messages

    phase = session.get("current_phase", "context_gathering")
    connection_id = session["connection_id"]
    org_id = session["org_id"]
    idx = session.get("current_item_index", 0)

    # ── Phase handlers ────────────────────────────────────────────────────────

    if phase == "context_gathering":
        # Store org context and advance to table_review
        session["context_summary"] = user_message[:1000]
        session["current_phase"] = "table_review"
        session["current_item_index"] = 0
        response_text = _PHASE_GREETING["table_review"]

        # Present first table
        first_tbl = await _get_next_review_table(connection_id, 0, platform_pool)
        if first_tbl:
            response_text += (
                f"\n\nFirst table: I found a table called '{first_tbl['physical_table']}'. "
                f"I've labelled it '{first_tbl['logical_entity']}'."
                + (f" My description: {first_tbl['description']}" if first_tbl.get("description") else "")
                + "\n\nDoes that label and description sound right? If not, how would you describe it?"
            )
        else:
            # No tables need review — skip to column_review
            session["current_phase"] = "column_review"

    elif phase == "table_review":
        # Apply any correction from the admin, mark as reviewed, advance
        tbl = await _get_next_review_table(connection_id, idx, platform_pool)
        if tbl:
            await _apply_table_correction(connection_id, tbl["physical_table"], user_message, session, platform_pool)
            await _mark_table_reviewed(connection_id, tbl["physical_table"], platform_pool)
            session["items_reviewed"] = session.get("items_reviewed", 0) + 1
            idx += 1
            session["current_item_index"] = idx

        next_tbl = await _get_next_review_table(connection_id, idx, platform_pool)
        if next_tbl:
            response_text = await _call_wizard_groq(session, (
                f"Review table '{next_tbl['physical_table']}' labelled '{next_tbl['logical_entity']}'. "
                f"Description: {next_tbl.get('description', 'none')}. "
                "Ask the admin to confirm or correct this label."
            ), "(presenting next table)")
        else:
            # Move to column_review
            session["current_phase"] = "column_review"
            session["current_item_index"] = 0
            response_text = _PHASE_GREETING["column_review"]
            first_col = await _get_next_review_column(connection_id, 0, platform_pool)
            if first_col:
                response_text += (
                    f"\n\nI found a column called '{first_col['physical_column']}' "
                    f"in the '{first_col['logical_entity']}' table. "
                    f"(Data type: {first_col.get('data_type', 'unknown')}) "
                    f"I labelled it '{first_col['logical_name']}' but I'm not confident. "
                    "What does this column actually represent?"
                )
            else:
                session["current_phase"] = "glossary_build"
                response_text = _PHASE_GREETING["glossary_build"]

    elif phase == "column_review":
        col = await _get_next_review_column(connection_id, idx, platform_pool)
        if col:
            await _apply_column_correction(str(col["id"]), user_message, platform_pool)
            session["items_reviewed"] = session.get("items_reviewed", 0) + 1
            idx += 1
            session["current_item_index"] = idx

            # Try to extract glossary terms from this exchange
            try:
                new_terms = await _extract_and_save_glossary(
                    user_message, session.get("context_summary", ""),
                    connection_id, org_id, platform_pool,
                )
            except Exception:
                pass

        next_col = await _get_next_review_column(connection_id, idx, platform_pool)
        if next_col:
            response_text = (
                f"Got it! Next: column '{next_col['physical_column']}' "
                f"in '{next_col['logical_entity']}' table "
                f"(type: {next_col.get('data_type', 'unknown')}, "
                f"current label: '{next_col['logical_name']}'). "
                "What does this column represent?"
            )
        else:
            session["current_phase"] = "glossary_build"
            session["current_item_index"] = 0
            response_text = _PHASE_GREETING["glossary_build"]

    elif phase == "glossary_build":
        # Extract and save any glossary terms mentioned
        try:
            new_terms = await _extract_and_save_glossary(
                user_message, session.get("context_summary", ""),
                connection_id, org_id, platform_pool,
            )
        except Exception:
            new_terms = []

        # After 1 round of glossary building, advance
        if session.get("current_item_index", 0) >= 1:
            session["current_phase"] = "example_generation"
            response_text = _PHASE_GREETING["example_generation"]
        else:
            session["current_item_index"] = session.get("current_item_index", 0) + 1
            session["items_reviewed"] = session.get("items_reviewed", 0) + 1
            if new_terms:
                term_names = ", ".join(t.get("term", "") for t in new_terms)
                response_text = (
                    f"Excellent! I've recorded: {term_names}. "
                    "Are there any other important terms or metrics I should know about? "
                    "(Type 'done' when you're finished.)"
                )
            elif "done" in user_message.lower():
                session["current_phase"] = "example_generation"
                response_text = _PHASE_GREETING["example_generation"]
            else:
                response_text = await _call_wizard_groq(
                    session,
                    "Admin provided glossary information. Ask if there are more terms.",
                    user_message,
                )

    elif phase == "example_generation":
        # Generate few-shot examples and finalize
        try:
            mappings = await _load_all_mappings(connection_id, platform_pool)
            from app.services.schema_sage.few_shot_builder import generate_examples
            examples = await generate_examples(
                context_summary=session.get("context_summary", ""),
                semantic_map=mappings,
                connection_id=connection_id,
                org_id=org_id,
                db_type="unknown",
                platform_pool=platform_pool,
            )
            session["items_reviewed"] = session.get("items_reviewed", 0) + 1
            session["current_phase"] = "complete"
            session["status"] = "complete"
            session["completed_at"] = datetime.now(timezone.utc).isoformat()
            example_count = len(examples)
            response_text = (
                f"All done! I've generated {example_count} example queries and "
                "your semantic layer is now set up. Your team can now use natural "
                "language queries against this database. You can review and edit all "
                "mappings via the admin panel."
            )
        except Exception as exc:
            logger.warning("Example generation in wizard failed: %s", exc)
            session["current_phase"] = "complete"
            session["status"] = "complete"
            response_text = (
                "Your semantic mappings are complete. Example queries will be "
                "generated automatically in the background."
            )
    else:
        response_text = "This session is complete. Thank you!"
        session["status"] = "complete"

    # Append assistant response to history
    messages.append({"role": "assistant", "content": response_text})
    session["messages"] = messages

    await _save_session(session, platform_pool)

    return WizardResponse(
        response=response_text,
        phase=session.get("current_phase", phase),
        current_item_index=session.get("current_item_index", idx),
        items_reviewed=session.get("items_reviewed", 0),
        items_total=session.get("items_total", 1),
        progress_pct=_progress(session),
        session_complete=session.get("status") == "complete",
    )


async def _extract_and_save_glossary(
    text: str,
    context_summary: str,
    connection_id: str,
    org_id: str,
    platform_pool,
) -> List[Dict]:
    from app.services.schema_sage.glossary import extract_glossary_from_text, save_glossary_entries
    terms = await extract_glossary_from_text(text, context_summary, connection_id, org_id)
    if terms:
        await save_glossary_entries(terms, connection_id, org_id, platform_pool, source="wizard")
    return terms


async def _load_all_mappings(connection_id: str, platform_pool) -> List[Dict[str, Any]]:
    """Load all semantic mappings as plain dicts for few-shot generation."""
    try:
        async with platform_pool.acquire() as db:
            rows = await db.fetch(
                """
                SELECT sm.physical_table, sm.logical_entity, sm.description,
                       json_agg(json_build_object(
                           'physical_column', cm.physical_column,
                           'logical_name', cm.logical_name,
                           'business_label', cm.business_label,
                           'is_pii', cm.is_pii,
                           'is_metric', cm.is_metric
                       )) AS columns
                FROM sage_semantic_mappings sm
                JOIN sage_column_mappings cm ON cm.mapping_id = sm.id
                WHERE sm.connection_id = $1 AND sm.is_active = TRUE
                GROUP BY sm.physical_table, sm.logical_entity, sm.description
                """,
                connection_id,
            )
        return [dict(r) for r in rows]
    except Exception:
        return []
