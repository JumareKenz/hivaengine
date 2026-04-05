"""
Envelope encryption for org database credentials.

Two-layer design
────────────────
  Layer 1 – Data Encryption Key (DEK)
    • 256-bit random AES-GCM key generated per connection.
    • Encrypts each sensitive field individually
      (host, database_name, username, password).

  Layer 2 – Key Encryption Key (KEK)
    • If Vault transit is enabled  → Vault wraps/unwraps the DEK.
    • Otherwise                    → HKDF-SHA256(MASTER_ENCRYPTION_KEY, salt=org_id)
                                     wraps/unwraps the DEK locally.

The wrapped DEK is stored in org_db_connections.encryption_key_id.
Vault ciphertexts are prefixed "vault:v"; local ciphertexts are plain base64.

Security notes
──────────────
• DEKs are bytearray so callers can _zero_bytes() them after use.
• This module NEVER logs credentials or field values.
• Exceptions that would expose a secret are caught and re-raised sanitised.
"""

from __future__ import annotations

import base64
import logging
import os
from typing import Dict, Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

logger = logging.getLogger("hiva.platform.crypto")

_NONCE_LEN = 12  # 96-bit / 12 bytes — NIST recommended for AES-GCM

SENSITIVE_FIELDS = frozenset(
    {"host", "database_name", "username", "password", "ssl_ca_cert"}
)


# ── Low-level helpers ──────────────────────────────────────────────────────────

def _zero_bytes(buf: bytearray) -> None:
    """Overwrite a bytearray in place to reduce the window a key lives in memory."""
    n = len(buf)
    if n:
        buf[:] = b"\x00" * n


def _b64_encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _b64_decode(data: str) -> bytes:
    return base64.b64decode(data)


# ── Per-field AES-256-GCM ─────────────────────────────────────────────────────

def _gcm_encrypt(plaintext: str, dek: bytearray) -> str:
    """AES-256-GCM encrypt a single string field.
    Output: base64(nonce || ciphertext+tag)
    """
    nonce = os.urandom(_NONCE_LEN)
    ct_and_tag = AESGCM(bytes(dek)).encrypt(nonce, plaintext.encode("utf-8"), None)
    return _b64_encode(nonce + ct_and_tag)


def _gcm_decrypt(ciphertext_b64: str, dek: bytearray) -> str:
    """AES-256-GCM decrypt a single field.  Raises ValueError on auth failure."""
    raw = _b64_decode(ciphertext_b64)
    nonce, ct_and_tag = raw[:_NONCE_LEN], raw[_NONCE_LEN:]
    plaintext_bytes = AESGCM(bytes(dek)).decrypt(nonce, ct_and_tag, None)
    return plaintext_bytes.decode("utf-8")


# ── HKDF-based local KEK ──────────────────────────────────────────────────────

def _derive_kek(master_key: bytes, org_id: str) -> bytearray:
    """Derive a per-org 256-bit KEK using HKDF-SHA256."""
    kdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=org_id.encode("utf-8"),
        info=b"hiva-platform-kek-v1",
    )
    return bytearray(kdf.derive(master_key))


def _local_wrap_dek(dek: bytearray, master_key: bytes, org_id: str) -> str:
    """Wrap (encrypt) a DEK using the HKDF-derived per-org KEK."""
    kek = _derive_kek(master_key, org_id)
    try:
        nonce = os.urandom(_NONCE_LEN)
        wrapped = AESGCM(bytes(kek)).encrypt(nonce, bytes(dek), org_id.encode("utf-8"))
        return _b64_encode(nonce + wrapped)
    finally:
        _zero_bytes(kek)


def _local_unwrap_dek(wrapped_b64: str, master_key: bytes, org_id: str) -> bytearray:
    """Unwrap a locally-wrapped DEK.  Caller must _zero_bytes() the result."""
    kek = _derive_kek(master_key, org_id)
    try:
        raw = _b64_decode(wrapped_b64)
        nonce, ct_and_tag = raw[:_NONCE_LEN], raw[_NONCE_LEN:]
        return bytearray(
            AESGCM(bytes(kek)).decrypt(nonce, ct_and_tag, org_id.encode("utf-8"))
        )
    finally:
        _zero_bytes(kek)


# ── Main class ────────────────────────────────────────────────────────────────

class CredentialCrypto:
    """
    Envelope encryption for per-org database credentials.

    Instantiate once at startup via init_crypto().
    Singleton available via get_crypto().
    """

    def __init__(
        self,
        *,
        master_key_b64: Optional[str] = None,
        vault_client=None,
        vault_transit_mount: str = "transit",
    ):
        self._vault = vault_client
        self._transit_mount = vault_transit_mount
        self._master_key: Optional[bytes] = None

        if vault_client is None:
            if not master_key_b64:
                raise ValueError(
                    "Either vault_client or MASTER_ENCRYPTION_KEY must be provided."
                )
            raw = _b64_decode(master_key_b64)
            if len(raw) != 32:
                raise ValueError(
                    f"MASTER_ENCRYPTION_KEY must decode to exactly 32 bytes; "
                    f"got {len(raw)} bytes."
                )
            self._master_key = raw
            logger.info("CredentialCrypto: local HKDF key derivation active")
        else:
            logger.info(
                "CredentialCrypto: Vault transit mount '%s' active", vault_transit_mount
            )

    def generate_dek(self) -> bytearray:
        """Return a fresh cryptographically random 256-bit DEK as a mutable bytearray."""
        return bytearray(os.urandom(32))

    def wrap_dek(self, dek: bytearray, org_id: str) -> str:
        """Encrypt a DEK under the org KEK. Returns opaque string safe for DB storage."""
        if self._vault is not None:
            return self._vault_wrap(dek, org_id)
        return _local_wrap_dek(dek, self._master_key, org_id)  # type: ignore[arg-type]

    def unwrap_dek(self, key_id: str, org_id: str) -> bytearray:
        """Decrypt a stored key_id back to the raw DEK. Caller must _zero_bytes() it."""
        if key_id.startswith("vault:"):
            return self._vault_unwrap(key_id, org_id)
        return _local_unwrap_dek(key_id, self._master_key, org_id)  # type: ignore[arg-type]

    def _vault_wrap(self, dek: bytearray, org_id: str) -> str:
        try:
            plaintext_b64 = _b64_encode(bytes(dek))
            try:
                self._vault._client.secrets.transit.create_key(
                    name=f"hiva-org-{org_id}",
                    mount_point=self._transit_mount,
                )
            except Exception:
                pass  # Key likely already exists
            resp = self._vault._client.secrets.transit.encrypt_data(
                name=f"hiva-org-{org_id}",
                plaintext=plaintext_b64,
                mount_point=self._transit_mount,
            )
            return resp["data"]["ciphertext"]
        except Exception as exc:
            raise RuntimeError("Vault DEK wrap failed") from exc

    def _vault_unwrap(self, ciphertext: str, org_id: str) -> bytearray:
        try:
            resp = self._vault._client.secrets.transit.decrypt_data(
                name=f"hiva-org-{org_id}",
                ciphertext=ciphertext,
                mount_point=self._transit_mount,
            )
            return bytearray(_b64_decode(resp["data"]["plaintext"]))
        except Exception as exc:
            raise RuntimeError("Vault DEK unwrap failed") from exc

    def encrypt_field(self, plaintext: str, dek: bytearray) -> str:
        return _gcm_encrypt(plaintext, dek)

    def decrypt_field(self, ciphertext_b64: str, dek: bytearray) -> str:
        return _gcm_decrypt(ciphertext_b64, dek)

    def encrypt_connection(self, fields: Dict[str, str], dek: bytearray) -> Dict[str, str]:
        """Encrypt all supplied credential fields with the given DEK."""
        return {k: _gcm_encrypt(v, dek) for k, v in fields.items() if v is not None}

    def decrypt_connection(self, encrypted: Dict[str, str], dek: bytearray) -> Dict[str, str]:
        """Decrypt a dict of ciphertext values. Zero dek immediately after calling."""
        return {k: _gcm_decrypt(v, dek) for k, v in encrypted.items()}


# ── Module-level singleton ────────────────────────────────────────────────────

_crypto_instance: Optional[CredentialCrypto] = None


def init_crypto(
    master_key_b64: Optional[str] = None,
    vault_client=None,
    vault_transit_mount: str = "transit",
) -> CredentialCrypto:
    """Initialise the global CredentialCrypto singleton. Call once at startup."""
    global _crypto_instance
    _crypto_instance = CredentialCrypto(
        master_key_b64=master_key_b64,
        vault_client=vault_client,
        vault_transit_mount=vault_transit_mount,
    )
    return _crypto_instance


def get_crypto() -> CredentialCrypto:
    """Return the singleton. Raises RuntimeError if not yet initialised."""
    if _crypto_instance is None:
        raise RuntimeError(
            "CredentialCrypto not initialised. "
            "Set MASTER_ENCRYPTION_KEY and restart the service."
        )
    return _crypto_instance


def is_crypto_available() -> bool:
    return _crypto_instance is not None
