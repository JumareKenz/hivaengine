"""Unit tests for per-product API key scoping (require_scoped_org + ApiKeyCreate.scope).

Deliberately does not go through the full HTTP/DB fixture (tests/conftest.py's `client` fixture)
— that path hits this repo's pre-existing SQLite test-DB flakiness (confirmed unrelated to this
change: it fails identically on create_organization, a route untouched by this work, with "no
such table: organizations"; tests/vetting/test_list_claims_route.py documents the same issue).
Instead, this mirrors that file's approach of testing the dependency's own logic directly: build
a fake ApiKey row and a minimal fake AsyncSession, and call require_scoped_org's inner dependency
function (or the resolve helper it shares with get_current_org) directly.
"""

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.core.security import _resolve_active_api_key, require_scoped_org
from app.schemas.organization import ApiKeyCreate

# require_scoped_org now also debits the HIU ledger once scope/chatbot_id checks pass — mocked
# out in every "accepting" test below so this file stays focused on scope/chatbot_id logic; the
# ledger's own correctness is covered separately in tests/unit/test_hiu_ledger.py.
def _patch_hiu_debit():
    return patch("app.core.security.hiu_ledger.debit", new_callable=AsyncMock, return_value=99)


def _make_key(
    *,
    scope: list[str] | None = None,
    chatbot_id: uuid.UUID | None = None,
    is_active: bool = True,
    expires_at=None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        key_hash="irrelevant-for-these-tests",
        is_active=is_active,
        scope=scope,
        chatbot_id=chatbot_id,
        expires_at=expires_at,
    )


def _make_db(db_key, org):
    """A minimal fake AsyncSession: execute() always returns a result whose
    scalar_one_or_none() yields db_key on the first call (the ApiKey lookup) and org on the
    second (the Organization lookup) — matching _resolve_active_api_key /
    _load_active_org's call order. update()/commit() calls are no-ops."""
    calls = {"n": 0}

    async def execute(*_args, **_kwargs):
        calls["n"] += 1
        result = SimpleNamespace()
        result.scalar_one_or_none = lambda: db_key if calls["n"] == 1 else org
        return result

    db = SimpleNamespace()
    db.execute = execute
    return db


def _make_org(org_id: uuid.UUID) -> SimpleNamespace:
    return SimpleNamespace(id=org_id, is_active=True)


class TestResolveActiveApiKey:
    @pytest.mark.asyncio
    async def test_missing_header_is_401(self):
        with pytest.raises(HTTPException) as exc:
            await _resolve_active_api_key(None, db=SimpleNamespace())
        assert exc.value.status_code == 401

    @pytest.mark.asyncio
    async def test_expired_key_is_401(self):
        key = _make_key(expires_at=datetime.now(timezone.utc) - timedelta(days=1))
        db = _make_db(key, org=None)
        with pytest.raises(HTTPException) as exc:
            await _resolve_active_api_key("raw-key", db)
        assert exc.value.status_code == 401


class TestRequireScopedOrg:
    @pytest.mark.asyncio
    async def test_unscoped_key_passes_any_required_scope(self):
        key = _make_key(scope=None)
        org = _make_org(key.organization_id)
        db = _make_db(key, org)

        dependency = require_scoped_org("vetting")
        with _patch_hiu_debit():
            result = await dependency(api_key="raw-key", chatbot_id=None, db=db)
        assert result is org

    @pytest.mark.asyncio
    async def test_scoped_key_rejects_a_surface_it_does_not_list(self):
        key = _make_key(scope=["documents"])
        db = _make_db(key, org=_make_org(key.organization_id))

        dependency = require_scoped_org("vetting")
        with pytest.raises(HTTPException) as exc:
            await dependency(api_key="raw-key", chatbot_id=None, db=db)
        assert exc.value.status_code == 403
        assert "vetting" in exc.value.detail

    @pytest.mark.asyncio
    async def test_scoped_key_accepts_a_surface_it_lists(self):
        key = _make_key(scope=["vetting", "documents"])
        org = _make_org(key.organization_id)
        db = _make_db(key, org)

        dependency = require_scoped_org("vetting")
        with _patch_hiu_debit():
            result = await dependency(api_key="raw-key", chatbot_id=None, db=db)
        assert result is org

    @pytest.mark.asyncio
    async def test_chatbot_restricted_key_rejects_a_different_chatbot_id(self):
        key = _make_key(scope=["documents"], chatbot_id=uuid.uuid4())
        db = _make_db(key, org=_make_org(key.organization_id))

        dependency = require_scoped_org("documents")
        with pytest.raises(HTTPException) as exc:
            await dependency(api_key="raw-key", chatbot_id=uuid.uuid4(), db=db)
        assert exc.value.status_code == 403
        assert "different chatbot" in exc.value.detail

    @pytest.mark.asyncio
    async def test_chatbot_restricted_key_accepts_the_matching_chatbot_id(self):
        cid = uuid.uuid4()
        key = _make_key(scope=["documents"], chatbot_id=cid)
        org = _make_org(key.organization_id)
        db = _make_db(key, org)

        dependency = require_scoped_org("documents")
        with _patch_hiu_debit():
            result = await dependency(api_key="raw-key", chatbot_id=cid, db=db)
        assert result is org

    @pytest.mark.asyncio
    async def test_chatbot_restricted_key_rejects_a_collection_level_route_regardless_of_path(self):
        """create_chatbot/list_chatbots have no chatbot_id path param at all — a key restricted
        to one chatbot must not be able to reach org-wide chatbot management through them."""
        key = _make_key(scope=["chatbots"], chatbot_id=uuid.uuid4())
        db = _make_db(key, org=_make_org(key.organization_id))

        dependency = require_scoped_org("chatbots", collection_level=True)
        with pytest.raises(HTTPException) as exc:
            await dependency(api_key="raw-key", chatbot_id=None, db=db)
        assert exc.value.status_code == 403
        assert "single chatbot" in exc.value.detail

    @pytest.mark.asyncio
    async def test_unrestricted_key_passes_collection_level_route(self):
        key = _make_key(scope=["chatbots"], chatbot_id=None)
        org = _make_org(key.organization_id)
        db = _make_db(key, org)

        dependency = require_scoped_org("chatbots", collection_level=True)
        with _patch_hiu_debit():
            result = await dependency(api_key="raw-key", chatbot_id=None, db=db)
        assert result is org

    @pytest.mark.asyncio
    async def test_hiu_category_and_action_reach_the_ledger_debit_call(self):
        """A route wired with hiu_category/hiu_action (e.g. documents.py's
        _require_documents_ingest vs _require_documents_crud) must have that specific action
        reach hiu_ledger.debit, not just the coarse scope — otherwise upload and list would
        silently bill at the same flat rate despite doing very different amounts of work."""
        key = _make_key(scope=["documents"])
        org = _make_org(key.organization_id)
        db = _make_db(key, org)

        dependency = require_scoped_org(
            "documents", hiu_category="document_intelligence", hiu_action="extract_structured_data",
        )
        with patch("app.core.security.hiu_ledger.debit", new_callable=AsyncMock, return_value=99) as mock_debit:
            await dependency(api_key="raw-key", chatbot_id=None, db=db)
        _, kwargs = mock_debit.call_args
        assert kwargs["category"] == "document_intelligence"
        assert kwargs["action"] == "extract_structured_data"


class TestApiKeyCreateScopeValidation:
    def test_unknown_scope_is_rejected(self):
        with pytest.raises(ValidationError):
            ApiKeyCreate(label="test", scope=["not-a-real-surface"])

    def test_known_scopes_are_accepted(self):
        data = ApiKeyCreate(label="test", scope=["documents", "vetting"])
        assert data.scope == ["documents", "vetting"]

    def test_none_scope_is_accepted_as_unrestricted(self):
        data = ApiKeyCreate(label="test", scope=None)
        assert data.scope is None

    def test_scope_omitted_entirely_defaults_to_none(self):
        data = ApiKeyCreate(label="test")
        assert data.scope is None
