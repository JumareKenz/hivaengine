"""URL-safe slug generation with conflict resolution."""

import re
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


def slugify(text: str) -> str:
    """Convert text to URL-safe slug."""
    text = text.lower().strip()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[\s_]+", "-", text)
    text = re.sub(r"-+", "-", text)
    return text.strip("-")[:80]


async def generate_unique_slug(
    db: AsyncSession,
    model_class,
    name: str,
    existing_id: uuid.UUID | None = None,
) -> str:
    """Generate a unique slug, appending a suffix if needed."""
    base_slug = slugify(name)
    if not base_slug:
        base_slug = "item"

    slug = base_slug
    counter = 1
    while True:
        query = select(model_class.id).where(model_class.slug == slug)
        if existing_id:
            query = query.where(model_class.id != existing_id)
        result = await db.execute(query)
        if result.scalar_one_or_none() is None:
            return slug
        slug = f"{base_slug}-{counter}"
        counter += 1
