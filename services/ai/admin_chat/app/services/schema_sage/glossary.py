"""
Business Glossary builder — extracts and stores org-specific concept/metric definitions.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger("hiva.sage.glossary")


async def save_glossary_entries(
    entries: List[Dict[str, Any]],
    connection_id: str,
    org_id: str,
    platform_pool,
    source: str = "wizard",
) -> int:
    """Upsert glossary entries. Returns count saved."""
    if not entries or not platform_pool:
        return 0

    now = datetime.now(timezone.utc)
    saved = 0
    async with platform_pool.acquire() as db:
        for entry in entries:
            term = entry.get("term", "").strip()
            definition = entry.get("definition", "").strip()
            if not term or not definition:
                continue
            try:
                await db.execute(
                    """
                    INSERT INTO sage_business_glossary
                        (id, connection_id, org_id, term, definition,
                         physical_mapping, synonyms, source, created_at, updated_at)
                    VALUES ($1,$2,$3,$4,$5,$6::jsonb,$7::jsonb,$8,$9,$9)
                    ON CONFLICT (connection_id, term) DO UPDATE SET
                        definition = EXCLUDED.definition,
                        physical_mapping = EXCLUDED.physical_mapping,
                        synonyms = EXCLUDED.synonyms,
                        source = EXCLUDED.source,
                        updated_at = NOW()
                    """,
                    str(uuid.uuid4()), connection_id, org_id,
                    term, definition,
                    json.dumps(entry.get("physical_mapping")),
                    json.dumps(entry.get("synonyms", [])),
                    source, now,
                )
                saved += 1
            except Exception as exc:
                logger.debug("Glossary upsert failed for term '%s': %s", term, exc)
    return saved


async def get_glossary(
    connection_id: str,
    org_id: str,
    platform_pool,
) -> List[Dict[str, Any]]:
    """Fetch all glossary entries for a connection."""
    if not platform_pool:
        return []
    try:
        async with platform_pool.acquire() as db:
            rows = await db.fetch(
                """
                SELECT id, term, definition, physical_mapping, synonyms, source,
                       created_at, updated_at
                FROM sage_business_glossary
                WHERE connection_id = $1 AND org_id = $2
                ORDER BY term
                """,
                connection_id, org_id,
            )
        return [dict(r) for r in rows]
    except Exception as exc:
        logger.warning("Glossary fetch failed: %s", exc)
        return []


async def extract_glossary_from_text(
    text: str,
    context_summary: str,
    connection_id: str,
    org_id: str,
) -> List[Dict[str, Any]]:
    """
    Use Groq to extract glossary entries from a wizard conversation turn.
    Returns a list of {term, definition, synonyms} dicts.
    """
    from app.services.groq_client import groq_client

    prompt = (
        f"Organization context: {context_summary}\n\n"
        f"Conversation text:\n{text}\n\n"
        "Extract any business terms, metrics, or concepts that the user defined or described. "
        "Return a JSON array of objects with keys: term, definition, synonyms (array of strings). "
        "Only extract terms the user explicitly defined — do not invent terms. "
        "Return [] if no terms were defined. Return ONLY the JSON array."
    )
    try:
        raw = await groq_client.generate(
            prompt=prompt,
            system_prompt="You extract business glossary entries from text. Return only valid JSON.",
            temperature=0.0,
            max_tokens=800,
        )
        import re as _re
        clean = _re.sub(r"```(?:json)?", "", raw).strip().strip("`").strip()
        if clean.startswith("{"):
            clean = f"[{clean}]"
        entries = json.loads(clean)
        if isinstance(entries, list):
            return entries
    except Exception as exc:
        logger.debug("Glossary extraction failed: %s", exc)
    return []
