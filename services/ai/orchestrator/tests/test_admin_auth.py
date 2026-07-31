"""
Real RS256 exercise of `require_platform_admin` — confirms a token minted with
`"roles": ["platform:admin"]` is already recognized end to end with zero changes to the auth
layer (see admin_auth.py's module docstring for why), and that ordinary `org_admin`/`org_viewer`
org-scoped tokens are correctly refused despite being otherwise perfectly valid, verified tokens.

Mirrors test_auth.py's real-keypair pattern rather than inventing a new one.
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
from app.core.admin_auth import require_platform_admin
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
async def test_a_token_carrying_the_platform_admin_role_is_accepted(keypair):
    """No new auth mechanism was built for this — this is the whole claim under test: the raw JWT
    `roles` array already flows through get_current_user into UserContext.roles unmodified."""
    token = _mint(keypair, roles=["platform:admin"])
    user = await get_current_user(_creds(token))

    admin = await require_platform_admin(user)

    assert admin.user_id == "user-123"


@pytest.mark.asyncio
async def test_an_ordinary_org_admin_token_is_refused_despite_being_fully_valid(keypair):
    """A real, correctly-signed, unexpired, org_admin-roled token — refused not because anything
    about the token is wrong, but because org_admin is a tenant-scoped role and this is a
    platform-wide action. Confirms authorization is layered on top of authentication, not
    conflated with it."""
    token = _mint(keypair, org_role="org_admin")  # no "roles" claim at all
    user = await get_current_user(_creds(token))

    with pytest.raises(HTTPException) as exc:
        await require_platform_admin(user)

    assert exc.value.status_code == 403
    assert "platform:admin" in exc.value.detail


@pytest.mark.asyncio
async def test_uses_the_shared_roles_constant_not_a_hand_typed_string(keypair):
    """Confirms admin_auth.py's PLATFORM_ADMIN_ROLE constant is the same value as
    shared.auth.roles.Roles.PLATFORM_ADMIN — if the two ever drifted (one changed without the
    other), a token minted with the canonical role would stop being recognized, silently."""
    from shared.auth.roles import Roles

    from app.core.admin_auth import PLATFORM_ADMIN_ROLE

    assert PLATFORM_ADMIN_ROLE == Roles.PLATFORM_ADMIN

    token = _mint(keypair, roles=[Roles.PLATFORM_ADMIN])
    user = await get_current_user(_creds(token))

    admin = await require_platform_admin(user)

    assert admin is not None
