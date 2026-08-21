"""
Envelope encryption for reversibly-pseudonymized PHI values (ADR-011).

Copied verbatim from the orchestrator's app/core/phi_crypto.py (per the HIVA Connect migration
decision: reuse phi_crypto.py/phi_token_service.py/phi_key_manager.py as-is) — only the two
config/import lines that depend on this codebase's own layout differ from the original; the crypto
itself is byte-for-byte identical. This service now performs the DECRYPT half of the same envelope
scheme the orchestrator's tokenize path still performs the ENCRYPT half of.

Ports the exact two-layer shape already proven in production by
`chatbot_platform/app/core/credential_crypto.py`'s `CredentialCrypto`:

  Layer 1 – Data Encryption Key (DEK)
    256-bit random AES-GCM key generated per tenant. Encrypts each de-identified value.

  Layer 2 – Key Encryption Key (KEK)
    Real Vault Transit when `VAULT_ROLE_ID`/`VAULT_SECRET_ID` are configured (each tenant gets its
    own named transit key, `hiva-phi-<tenant_id>`, auto-created on first wrap — mirrors
    `CredentialCrypto._vault_wrap`'s `hiva-org-<org_id>` pattern exactly). Falls back to
    HKDF-SHA256(PHI_MASTER_ENCRYPTION_KEY, salt=tenant_id) wrapping locally when Vault isn't
    configured. Both modes coexist permanently, not just during a migration window: `unwrap_dek`/
    `unwrap_hmac_key` dispatch on the wrapped value's own prefix (Vault ciphertexts always start
    with `"vault:"`, local ones never do), so tenant keys wrapped before Vault was wired stay
    readable exactly as `CredentialCrypto.unwrap_dek` already does for connection credentials.

A second, independently-wrapped key exists for HMAC lookup hashing (`hmac_lookup_key`) — never the
same key as the DEK. Reusing one key for both AEAD and HMAC purposes is the mistake this separation
exists to prevent, even though today's local-fallback KEK derivation could technically produce two
identical-looking keys if the same salt were used for both — `_derive_kek` is called with a
different `info` label for each, keeping them cryptographically independent even from the same
master key.

This module never logs plaintext values, keys, or key material.
"""

from __future__ import annotations

import base64
import os
from typing import Optional

from cryptography.hazmat.primitives import hashes, hmac as crypto_hmac
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_NONCE_LEN = 12  # 96-bit / 12 bytes — NIST recommended for AES-GCM


def _zero_bytes(buf: bytearray) -> None:
    """Overwrite a bytearray in place to reduce the window a key lives in memory."""
    n = len(buf)
    if n:
        buf[:] = b"\x00" * n


def _b64_encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _b64_decode(data: str) -> bytes:
    return base64.b64decode(data)


def _derive_kek(master_key: bytes, tenant_id: str, *, info: bytes) -> bytearray:
    """Per-tenant, per-purpose 256-bit KEK. `info` distinguishes the DEK-wrapping KEK from the
    HMAC-key-wrapping KEK derived from the same master key and tenant — HKDF's `info` parameter is
    exactly the mechanism meant for deriving multiple independent keys from one input key."""
    kdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=tenant_id.encode("utf-8"), info=info)
    return bytearray(kdf.derive(master_key))


def _local_wrap(secret: bytearray, master_key: bytes, tenant_id: str, *, info: bytes) -> str:
    kek = _derive_kek(master_key, tenant_id, info=info)
    try:
        nonce = os.urandom(_NONCE_LEN)
        wrapped = AESGCM(bytes(kek)).encrypt(nonce, bytes(secret), tenant_id.encode("utf-8"))
        return _b64_encode(nonce + wrapped)
    finally:
        _zero_bytes(kek)


def _local_unwrap(wrapped_b64: str, master_key: bytes, tenant_id: str, *, info: bytes) -> bytearray:
    kek = _derive_kek(master_key, tenant_id, info=info)
    try:
        raw = _b64_decode(wrapped_b64)
        nonce, ct_and_tag = raw[:_NONCE_LEN], raw[_NONCE_LEN:]
        return bytearray(AESGCM(bytes(kek)).decrypt(nonce, ct_and_tag, tenant_id.encode("utf-8")))
    finally:
        _zero_bytes(kek)


_DEK_INFO = b"hiva-phi-dek-wrap-v1"
_HMAC_KEY_INFO = b"hiva-phi-hmac-key-wrap-v1"


def _vault_key_name(tenant_id: str) -> str:
    """Matches the hiva-orchestrator-phi Vault policy's `transit/{keys,encrypt,decrypt}/hiva-phi-*`
    scope exactly — a token authenticated with that policy can wrap/unwrap PHI keys for any tenant
    but nothing outside this namespace (not chatbot_platform's hiva-org-* keys, not hiva-jwt-signing,
    no other secrets engine)."""
    return f"hiva-phi-{tenant_id}"


class PhiCrypto:
    """Instantiate once at startup via `init_phi_crypto()`. Singleton via `get_phi_crypto()`,
    matching this codebase's established `get_tool_registry()`/`get_model_router()` pattern."""

    def __init__(self, *, master_key_b64: Optional[str] = None, vault_client=None) -> None:
        self._vault = vault_client
        self._master_key: Optional[bytes] = None

        if not master_key_b64 and vault_client is None:
            raise ValueError("Either vault_client or PHI_MASTER_ENCRYPTION_KEY must be provided.")

        # Deliberately NOT `elif` — master_key_b64 is kept even when vault_client is also given,
        # so unwrap_dek/unwrap_hmac_key's local-wrap branch keeps working for any tenant key that
        # was wrapped before Vault was configured. Only wrapping (wrap_dek/wrap_hmac_key) actually
        # prefers vault_client when both are present; unwrapping always dispatches on the wrapped
        # value's own prefix, never on which mode is "currently" configured.
        if master_key_b64:
            raw = _b64_decode(master_key_b64)
            if len(raw) != 32:
                raise ValueError(
                    f"PHI_MASTER_ENCRYPTION_KEY must decode to exactly 32 bytes; got {len(raw)}."
                )
            self._master_key = raw

    # ── Vault Transit wrap/unwrap ───────────────────────────────────────────

    def _vault_wrap(self, secret: bytearray, tenant_id: str) -> str:
        key_name = _vault_key_name(tenant_id)
        self._vault.create_key_if_absent(key_name)
        plaintext_b64 = _b64_encode(bytes(secret))
        return self._vault.encrypt(key_name, plaintext_b64)

    def _vault_unwrap(self, wrapped: str, tenant_id: str) -> bytearray:
        key_name = _vault_key_name(tenant_id)
        plaintext_b64 = self._vault.decrypt(key_name, wrapped)
        return bytearray(_b64_decode(plaintext_b64))

    # ── DEK / HMAC-key generation ───────────────────────────────────────────

    def generate_key(self) -> bytearray:
        """Fresh cryptographically random 256-bit key — used for both a DEK and an HMAC key; the
        caller decides which by which wrap_* method it passes the result to."""
        return bytearray(os.urandom(32))

    def wrap_dek(self, dek: bytearray, tenant_id: str) -> str:
        if self._vault is not None:
            return self._vault_wrap(dek, tenant_id)
        return _local_wrap(dek, self._master_key, tenant_id, info=_DEK_INFO)  # type: ignore[arg-type]

    def unwrap_dek(self, wrapped: str, tenant_id: str) -> bytearray:
        if wrapped.startswith("vault:"):
            if self._vault is None:
                raise RuntimeError(
                    f"Tenant {tenant_id!r}'s DEK was wrapped by Vault, but this process has no "
                    "configured Vault client to unwrap it with — check VAULT_ROLE_ID/VAULT_SECRET_ID."
                )
            return self._vault_unwrap(wrapped, tenant_id)
        return _local_unwrap(wrapped, self._master_key, tenant_id, info=_DEK_INFO)  # type: ignore[arg-type]

    def wrap_hmac_key(self, key: bytearray, tenant_id: str) -> str:
        if self._vault is not None:
            return self._vault_wrap(key, tenant_id)
        return _local_wrap(key, self._master_key, tenant_id, info=_HMAC_KEY_INFO)  # type: ignore[arg-type]

    def unwrap_hmac_key(self, wrapped: str, tenant_id: str) -> bytearray:
        if wrapped.startswith("vault:"):
            if self._vault is None:
                raise RuntimeError(
                    f"Tenant {tenant_id!r}'s HMAC key was wrapped by Vault, but this process has no "
                    "configured Vault client to unwrap it with — check VAULT_ROLE_ID/VAULT_SECRET_ID."
                )
            return self._vault_unwrap(wrapped, tenant_id)
        return _local_unwrap(wrapped, self._master_key, tenant_id, info=_HMAC_KEY_INFO)  # type: ignore[arg-type]

    # ── Value encryption (AES-256-GCM) ──────────────────────────────────────

    def encrypt_value(self, plaintext: str, dek: bytearray) -> str:
        """Output: base64(nonce || ciphertext+tag)."""
        nonce = os.urandom(_NONCE_LEN)
        ct_and_tag = AESGCM(bytes(dek)).encrypt(nonce, plaintext.encode("utf-8"), None)
        return _b64_encode(nonce + ct_and_tag)

    def decrypt_value(self, ciphertext_b64: str, dek: bytearray) -> str:
        raw = _b64_decode(ciphertext_b64)
        nonce, ct_and_tag = raw[:_NONCE_LEN], raw[_NONCE_LEN:]
        return AESGCM(bytes(dek)).decrypt(nonce, ct_and_tag, None).decode("utf-8")

    # ── Deterministic lookup hash (HMAC-SHA256) ─────────────────────────────

    def hmac_value(self, plaintext: str, hmac_key: bytearray) -> str:
        """Deterministic: same `(plaintext, hmac_key)` always produces the same digest, which is
        what lets `phi_token_vault` deduplicate on `(tenant_id, column_key, value_lookup_hash)`
        instead of minting a fresh token for every occurrence of the same underlying value."""
        h = crypto_hmac.HMAC(bytes(hmac_key), hashes.SHA256())
        h.update(plaintext.encode("utf-8"))
        return _b64_encode(h.finalize())


_crypto_instance: Optional[PhiCrypto] = None


def init_phi_crypto(master_key_b64: Optional[str] = None, vault_client=None) -> PhiCrypto:
    global _crypto_instance
    _crypto_instance = PhiCrypto(master_key_b64=master_key_b64, vault_client=vault_client)
    return _crypto_instance


def get_phi_crypto() -> PhiCrypto:
    global _crypto_instance
    if _crypto_instance is None:
        from app.config import settings

        vault_client = None
        if settings.VAULT_ROLE_ID and settings.VAULT_SECRET_ID:
            from app.vault_transit_client import VaultTransitClient

            vault_client = VaultTransitClient(
                settings.VAULT_ADDR or "https://127.0.0.1:8200",
                settings.VAULT_ROLE_ID,
                settings.VAULT_SECRET_ID,
                mount_point=settings.VAULT_TRANSIT_MOUNT,
                cacert=settings.VAULT_CACERT,
            )
        _crypto_instance = PhiCrypto(
            master_key_b64=settings.PHI_MASTER_ENCRYPTION_KEY, vault_client=vault_client
        )
    return _crypto_instance
