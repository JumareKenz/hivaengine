"""
Unit tests for CredentialCrypto (local HKDF path – no Vault required).

Run:
  cd services/ai/admin_chat
  pytest tests/agency/test_credential_crypto.py -v
"""

import base64
import os
import pytest

from app.core.credential_crypto import (
    CredentialCrypto,
    _zero_bytes,
    _gcm_encrypt,
    _gcm_decrypt,
    _local_wrap_dek,
    _local_unwrap_dek,
)

# ── Fixtures ──────────────────────────────────────────────────────────────────

MASTER_KEY = base64.b64encode(os.urandom(32)).decode()
ORG_ID = "test-org-uuid-1234"


@pytest.fixture
def crypto() -> CredentialCrypto:
    return CredentialCrypto(master_key_b64=MASTER_KEY)


# ── DEK generation ────────────────────────────────────────────────────────────

def test_generate_dek_length(crypto):
    dek = crypto.generate_dek()
    assert len(dek) == 32
    _zero_bytes(dek)


def test_generate_dek_is_random(crypto):
    dek1 = crypto.generate_dek()
    dek2 = crypto.generate_dek()
    assert bytes(dek1) != bytes(dek2)
    _zero_bytes(dek1)
    _zero_bytes(dek2)


# ── Field encrypt / decrypt round-trip ───────────────────────────────────────

def test_field_roundtrip(crypto):
    dek = crypto.generate_dek()
    plaintext = "super-secret-password-123!"
    ct = crypto.encrypt_field(plaintext, dek)
    recovered = crypto.decrypt_field(ct, dek)
    assert recovered == plaintext
    _zero_bytes(dek)


def test_field_encrypt_different_nonces(crypto):
    """Same plaintext encrypted twice must produce different ciphertexts (random nonce)."""
    dek = crypto.generate_dek()
    pt = "same-password"
    ct1 = crypto.encrypt_field(pt, dek)
    ct2 = crypto.encrypt_field(pt, dek)
    assert ct1 != ct2  # Different nonces
    assert crypto.decrypt_field(ct1, dek) == pt
    assert crypto.decrypt_field(ct2, dek) == pt
    _zero_bytes(dek)


def test_field_wrong_dek_raises(crypto):
    dek1 = crypto.generate_dek()
    dek2 = crypto.generate_dek()
    ct = crypto.encrypt_field("secret", dek1)
    with pytest.raises(Exception):
        crypto.decrypt_field(ct, dek2)
    _zero_bytes(dek1)
    _zero_bytes(dek2)


# ── Connection dict encrypt / decrypt ─────────────────────────────────────────

def test_encrypt_connection_roundtrip(crypto):
    dek = crypto.generate_dek()
    fields = {
        "host": "10.0.0.5",
        "database_name": "osun_his",
        "username": "readonly_hiva",
        "password": "s3cr3t_pass!",
    }
    encrypted = crypto.encrypt_connection(fields, dek)

    # No plaintext should appear in encrypted values
    for key, ct in encrypted.items():
        assert fields[key] not in ct

    decrypted = crypto.decrypt_connection(encrypted, dek)
    assert decrypted == fields
    _zero_bytes(dek)


# ── DEK wrap / unwrap (local HKDF) ────────────────────────────────────────────

def test_wrap_unwrap_roundtrip(crypto):
    dek = crypto.generate_dek()
    dek_copy = bytearray(dek)  # preserve original for comparison

    wrapped = crypto.wrap_dek(dek, ORG_ID)
    assert isinstance(wrapped, str)
    assert len(wrapped) > 10
    # Must NOT start with "vault:" (local mode)
    assert not wrapped.startswith("vault:")

    recovered = crypto.unwrap_dek(wrapped, ORG_ID)
    assert bytes(recovered) == bytes(dek_copy)
    _zero_bytes(dek)
    _zero_bytes(dek_copy)
    _zero_bytes(recovered)


def test_different_org_ids_produce_different_wrappings(crypto):
    """Same DEK wrapped for org1 vs org2 must produce different key_ids."""
    dek = crypto.generate_dek()
    w1 = crypto.wrap_dek(bytearray(dek), "org-aaa")
    w2 = crypto.wrap_dek(bytearray(dek), "org-bbb")
    assert w1 != w2
    _zero_bytes(dek)


def test_cross_org_unwrap_fails(crypto):
    """DEK wrapped for org-A must NOT unwrap correctly for org-B."""
    dek = crypto.generate_dek()
    wrapped = crypto.wrap_dek(dek, "org-alpha")
    _zero_bytes(dek)
    with pytest.raises(Exception):
        recovered = crypto.unwrap_dek(wrapped, "org-beta")
        _zero_bytes(recovered)


# ── Master key validation ─────────────────────────────────────────────────────

def test_wrong_key_length_raises():
    bad_key = base64.b64encode(b"tooshort").decode()
    with pytest.raises(ValueError, match="32 bytes"):
        CredentialCrypto(master_key_b64=bad_key)


def test_no_key_and_no_vault_raises():
    with pytest.raises(ValueError, match="Either vault_client or MASTER_ENCRYPTION_KEY"):
        CredentialCrypto()


# ── _zero_bytes ───────────────────────────────────────────────────────────────

def test_zero_bytes_clears_buffer():
    buf = bytearray(b"sensitive-data-here")
    _zero_bytes(buf)
    # Buffer should be all zeros (best-effort on CPython)
    assert all(b == 0 for b in buf)


# ── Full end-to-end: encrypt connection → wrap DEK → unwrap → decrypt ─────────

def test_full_end_to_end(crypto):
    org_id = "e2e-org-uuid"
    connection_fields = {
        "host": "db.hospital.ng",
        "database_name": "claims_db",
        "username": "hiva_reader",
        "password": "Xk7!mN#pQr",
    }

    # Simulate connection creation
    dek = crypto.generate_dek()
    encrypted = crypto.encrypt_connection(connection_fields, dek)
    key_id = crypto.wrap_dek(dek, org_id)
    _zero_bytes(dek)

    # Simulate query-time decryption
    dek2 = crypto.unwrap_dek(key_id, org_id)
    recovered = crypto.decrypt_connection(encrypted, dek2)
    _zero_bytes(dek2)

    assert recovered == connection_fields

    # Ensure no plaintext leaked into encrypted values
    import json
    enc_str = json.dumps(encrypted)
    for value in connection_fields.values():
        assert value not in enc_str
