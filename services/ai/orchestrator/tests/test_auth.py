"""
Real RS256 verification exercised end-to-end against a freshly generated test keypair (never
the real /opt/hiva/keys/jwt-public.pem — that key's matching private key is intentionally not
available in this environment; verification-only services never hold it) — proves
app.core.auth.get_current_user actually validates signatures/expiry/issuer and maps claims onto
UserContext correctly, not just that the code parses.
"""

import time

from app.core import bootstrap  # noqa: F401 — must run before any `shared.*` import below

import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

import app.core.auth as auth_module
from app.core.auth import get_current_user


@pytest.fixture(scope="module")
def keypair():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    return private_pem, public_pem


@pytest.fixture(autouse=True)
def real_provider(keypair, monkeypatch):
    from shared.auth.jwt_provider import JWTProvider

    _, public_pem = keypair
    monkeypatch.setattr(auth_module, "_provider", JWTProvider(public_key=public_pem, issuer="hiva-auth"))


def _mint(keypair, **overrides) -> str:
    private_pem, _ = keypair
    now = int(time.time())
    payload = {
        "sub": "user-123",
        "org_id": "org-abc",
        "org_role": "org_admin",
        "org_name": "Test Org",
        "state_code": "OS",
        "exp": now + 3600,
        "iat": now,
        "iss": "hiva-auth",
        "jti": "jti-1",
        "type": "access",
        **overrides,
    }
    return pyjwt.encode(payload, private_pem, algorithm="RS256")


def _creds(token: str) -> HTTPAuthorizationCredentials:
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


@pytest.mark.asyncio
async def test_valid_token_maps_claims_to_user_context(keypair):
    token = _mint(keypair)
    user = await get_current_user(_creds(token))
    assert user.user_id == "user-123"
    assert user.tenant_id == "org-abc"
    assert "org_admin" in user.roles
    assert user.display_name == "Test Org"
    assert user.bearer_token == token


@pytest.mark.asyncio
async def test_missing_credentials_is_401():
    with pytest.raises(HTTPException) as exc_info:
        await get_current_user(None)
    assert exc_info.value.status_code == 401


@pytest.mark.asyncio
async def test_expired_token_is_401(keypair):
    # Well past JWTProvider's 60s clock-skew leeway (CLOCK_SKEW_SECONDS) — a token expired by
    # only a few seconds is legitimately still accepted, so -10s would not exercise this path.
    token = _mint(keypair, exp=int(time.time()) - 120)
    with pytest.raises(HTTPException) as exc_info:
        await get_current_user(_creds(token))
    assert exc_info.value.status_code == 401
    assert "expired" in exc_info.value.detail.lower()


@pytest.mark.asyncio
async def test_wrong_issuer_is_401(keypair):
    token = _mint(keypair, iss="someone-else")
    with pytest.raises(HTTPException) as exc_info:
        await get_current_user(_creds(token))
    assert exc_info.value.status_code == 401


@pytest.mark.asyncio
async def test_missing_org_id_claim_is_401(keypair):
    private_pem, _ = keypair
    now = int(time.time())
    payload = {
        "sub": "user-123", "exp": now + 3600, "iat": now, "iss": "hiva-auth",
        "jti": "jti-2", "type": "access",
    }
    token = pyjwt.encode(payload, private_pem, algorithm="RS256")
    with pytest.raises(HTTPException) as exc_info:
        await get_current_user(_creds(token))
    assert exc_info.value.status_code == 401
    assert "org_id" in exc_info.value.detail


@pytest.mark.asyncio
async def test_tampered_signature_is_rejected(keypair):
    token = _mint(keypair)
    tampered = token[:-4] + ("aaaa" if token[-4:] != "aaaa" else "bbbb")
    with pytest.raises(HTTPException) as exc_info:
        await get_current_user(_creds(tampered))
    assert exc_info.value.status_code == 401


@pytest.mark.asyncio
async def test_provider_unavailable_is_503(keypair, monkeypatch):
    # Resetting the cached singleton alone isn't enough — _get_provider() would just reload the
    # real key from the real (existing) default path. Point at a path that doesn't exist so the
    # reload itself fails, the way it would if the key were genuinely missing in deployment.
    monkeypatch.setattr(auth_module, "_provider", None)
    monkeypatch.setattr(auth_module.settings, "JWT_PUBLIC_KEY_PATH", "/nonexistent/jwt-public.pem")
    token = _mint(keypair)
    with pytest.raises(HTTPException) as exc_info:
        await get_current_user(_creds(token))
    assert exc_info.value.status_code == 503
