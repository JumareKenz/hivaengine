"""
Thin HTTP client over the HIVA orchestrator's structured-dataset upload list
(`GET /api/v2/data/uploads`) — backs the unified Upload Manager (`GET /agency/uploads`).

Forwards the caller's own bearer token rather than using a separate service credential: the
orchestrator verifies the exact same RS256 JWT this service issues (shared public key, confirmed
in `orchestrator/app/core/auth.py`'s own docstring), so a user's own token is already valid there —
mirroring the reverse-direction pattern the orchestrator's own `ChatbotPlatformClient` uses against
this service (`X-API-Key` / per-user auth, whichever the target route actually expects).
"""

import logging
from datetime import datetime

import httpx
from pydantic import BaseModel

from app.core.config import settings

logger = logging.getLogger(__name__)


class OrchestratorDatasetSummary(BaseModel):
    dataset_id: str
    display_name: str
    source_filename: str
    status: str
    row_count: int | None
    report_type: str | None
    created_at: datetime
    created_by: str  # orchestrator user id (JWT `sub`) — resolved to a display name in list_uploads()


async def list_structured_datasets(bearer_token: str) -> list[OrchestratorDatasetSummary]:
    """Returns [] on any failure (orchestrator unreachable, auth rejected, etc.) rather than
    raising — the unified upload list should still show this service's own document uploads even
    if the orchestrator is temporarily unavailable, matching this codebase's established
    graceful-degradation convention for cross-service calls."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                f"{settings.ORCHESTRATOR_BASE_URL}/api/v2/data/uploads",
                headers={"Authorization": f"Bearer {bearer_token}"},
            )
            response.raise_for_status()
            return [OrchestratorDatasetSummary.model_validate(d) for d in response.json()]
    except httpx.HTTPError as exc:
        logger.warning("Could not reach orchestrator for structured dataset list: %s", exc)
        return []
