"""
Real Vault Transit exercise of PhiCrypto's Vault-backed wrapping (ADR-011 fast-follow) — this
environment already runs a real, unsealed Vault with Transit enabled and an AppRole
(`hiva-orchestrator-phi`) scoped to `transit/{keys,encrypt,decrypt}/hiva-phi-*`. No mocking: every
test here hits the actual Vault server, matching this codebase's established convention of real
infra over mocks (see test_audit_chain.py et al.).

Requires VAULT_ROLE_ID/VAULT_SECRET_ID/VAULT_ADDR/VAULT_CACERT in the orchestrator's real .env —
skipped automatically (not failed) when they're absent, since not every environment running this
suite will have a Vault instance available.
"""

import base64
import os
import time
import uuid

import pytest

from app.core import bootstrap  # noqa: F401 — must import before any `shared.*` import, see its docstring
from app.core.config import settings
from app.core.phi_crypto import PhiCrypto

pytestmark = pytest.mark.skipif(
    not (settings.VAULT_ROLE_ID and settings.VAULT_SECRET_ID),
    reason="VAULT_ROLE_ID/VAULT_SECRET_ID not configured in this environment",
)


def _vault_client():
    from shared.auth.vault_transit_client import VaultTransitClient

    return VaultTransitClient(
        settings.VAULT_ADDR,
        settings.VAULT_ROLE_ID,
        settings.VAULT_SECRET_ID,
        mount_point=settings.VAULT_TRANSIT_MOUNT,
        cacert=settings.VAULT_CACERT,
    )


def test_vault_wrap_unwrap_round_trip_for_a_dek():
    crypto = PhiCrypto(vault_client=_vault_client())
    tenant_id = str(uuid.uuid4())
    dek = crypto.generate_key()

    wrapped = crypto.wrap_dek(dek, tenant_id)
    assert wrapped.startswith("vault:")

    unwrapped = crypto.unwrap_dek(wrapped, tenant_id)
    assert bytes(unwrapped) == bytes(dek)


def test_vault_wrap_unwrap_round_trip_for_an_hmac_key():
    crypto = PhiCrypto(vault_client=_vault_client())
    tenant_id = str(uuid.uuid4())
    key = crypto.generate_key()

    wrapped = crypto.wrap_hmac_key(key, tenant_id)
    assert wrapped.startswith("vault:")

    unwrapped = crypto.unwrap_hmac_key(wrapped, tenant_id)
    assert bytes(unwrapped) == bytes(key)


def test_two_tenants_get_independent_transit_keys():
    """A ciphertext wrapped under tenant A's named transit key must not decrypt under tenant B's —
    proves per-tenant key isolation actually holds at the Vault layer, not just in application logic."""
    crypto = PhiCrypto(vault_client=_vault_client())
    tenant_a, tenant_b = str(uuid.uuid4()), str(uuid.uuid4())
    dek = crypto.generate_key()

    wrapped_for_a = crypto.wrap_dek(dek, tenant_a)

    with pytest.raises(Exception):
        crypto.unwrap_dek(wrapped_for_a, tenant_b)


def test_dual_mode_still_unwraps_a_locally_wrapped_key_when_vault_is_also_configured():
    """The bug this test guards against: PhiCrypto.__init__ used to drop master_key_b64 entirely
    whenever a vault_client was also passed, which would have broken every tenant key wrapped
    before Vault was turned on the moment Vault got configured. master_key_b64 must survive
    alongside vault_client so unwrap_dek's local-wrap branch keeps working."""
    master_key_b64 = base64.b64encode(os.urandom(32)).decode()
    tenant_id = str(uuid.uuid4())

    local_only_crypto = PhiCrypto(master_key_b64=master_key_b64)
    dek = local_only_crypto.generate_key()
    wrapped_locally = local_only_crypto.wrap_dek(dek, tenant_id)
    assert not wrapped_locally.startswith("vault:")

    dual_mode_crypto = PhiCrypto(master_key_b64=master_key_b64, vault_client=_vault_client())
    unwrapped = dual_mode_crypto.unwrap_dek(wrapped_locally, tenant_id)
    assert bytes(unwrapped) == bytes(dek)


def test_wrapping_prefers_vault_when_both_are_configured():
    master_key_b64 = base64.b64encode(os.urandom(32)).decode()
    crypto = PhiCrypto(master_key_b64=master_key_b64, vault_client=_vault_client())
    tenant_id = str(uuid.uuid4())

    wrapped = crypto.wrap_dek(crypto.generate_key(), tenant_id)
    assert wrapped.startswith("vault:")


def test_vault_client_fails_fast_against_an_unreachable_address():
    """The bug this guards against: hvac.Client(url=..., verify=...) with no explicit timeout used
    to hang for as long as Vault took to respond (or forever, if it never did) — directly observed
    this session as an upload that never returned even after 15 minutes. 192.0.2.1 (RFC 5737
    TEST-NET-1) is guaranteed non-routable and drops packets silently rather than refusing the
    connection outright, so this genuinely exercises the configured timeout, not an instant
    connection-refused. Real network behavior, no mocking, matching this module's own convention."""
    from shared.auth.vault_transit_client import _REQUEST_TIMEOUT_SECONDS, VaultTransitClient

    started = time.monotonic()
    with pytest.raises(Exception):
        VaultTransitClient("https://192.0.2.1:8200", "fake-role-id", "fake-secret-id")
    elapsed = time.monotonic() - started

    # Bounded well above the configured timeout (network/CI scheduling slack) but nowhere near an
    # actual hang — this is the whole point: fails loud within seconds, not minutes.
    assert elapsed < _REQUEST_TIMEOUT_SECONDS * 3


def test_unwrapping_a_vault_wrapped_key_without_a_configured_vault_client_raises_clearly():
    master_key_b64 = base64.b64encode(os.urandom(32)).decode()
    tenant_id = str(uuid.uuid4())

    vault_crypto = PhiCrypto(master_key_b64=master_key_b64, vault_client=_vault_client())
    wrapped = vault_crypto.wrap_dek(vault_crypto.generate_key(), tenant_id)

    local_only_crypto = PhiCrypto(master_key_b64=master_key_b64)
    with pytest.raises(RuntimeError, match="no configured Vault client"):
        local_only_crypto.unwrap_dek(wrapped, tenant_id)
