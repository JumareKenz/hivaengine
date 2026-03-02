"""
Envelope encryption for org database credentials.

Two-layer design
────────────────
  Layer 1 – Data Encryption Key (DEK)
    • 256-bit random AES-GCM key generated per connection.
    • Used to AES-256-GCM encrypt each sensitive field individually
      (host, database_name, username, password).

  Layer 2 – Key Encryption Key (KEK)
    • If Vault transit is enabled  → Vault wraps/unwraps the DEK.
    • Otherwise                    → HKDF-SHA256(MASTER_ENCRYPTION_KEY, salt=org_id)
                                     wraps/unwraps the DEK locally.

The wrapped DEK is stored in `org_db_connections.encryption_key_id`.
Vault ciphertexts are prefixed "vault:v"; local ciphertexts are plain base64.

Security notes
──────────────
• DEKs are bytearray so callers can _zero_bytes() them after use.
• Python str cannot be truly zeroed (interning / GC), so decrypted
  password strings have a finite window of memory exposure.  For
  defence-in-depth, connection pools are built inside an isolated
  helper so the plaintext does not leak to calling stack frames.
• This module NEVER logs credentials.  Any exception that would expose
  a secret is caught here and re-raised with a sanitised message.
"""

from __future__ import annotations

import base64
import logging
import os
from typing import Dict, Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

logger = logging.getLogger("hiva.crypto")

# Nonce size for AES-256-GCM (96-bit / 12 bytes – NIST recommended)
_NONCE_LEN = 12

# Sensitive field names – used only for logging context (no values)
SENSITIVE_FIELDS = frozenset(
    {"host", "database_name", "username", "password", "ssl_ca_cert"}
)


# ── Low-level helpers ──────────────────────────────────────────────────────────

def _zero_bytes(buf: bytearray) -> None:
    """
    Overwrite a bytearray in place to reduce the window during which a key
    lives in memory.  Uses the Python buffer protocol (safe on all runtimes).

    Note: Python str objects cannot be zeroed this way; password strings
    may persist in memory briefly.  Keep the scope of decrypted strings as
    narrow as possible at call sites.
    """
    n = len(buf)
    if n:
        buf[:] = b"\x00" * n


def _b64_encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _b64_decode(data: str) -> bytes:
    return base64.b64decode(data)


# ── Per-field AES-256-GCM ─────────────────────────────────────────────────────

def _gcm_encrypt(plaintext: str, dek: bytearray) -> str:
    """
    AES-256-GCM encrypt a single string field.
    Output: base64(nonce || ciphertext+tag)  where tag is appended by AESGCM.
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
    """
    Derive a per-org 256-bit KEK using HKDF-SHA256.
    The salt is the org_id (treated as a domain-separation string).
    """
    kdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=org_id.encode("utf-8"),
        info=b"hiva-org-kek-v1",
    )
    return bytearray(kdf.derive(master_key))


def _local_wrap_dek(dek: bytearray, master_key: bytes, org_id: str) -> str:
    """
    Wrap (encrypt) a DEK using the HKDF-derived per-org KEK.
    Returns: base64(nonce || wrapped_dek_ciphertext+tag)
    """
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

    Instantiate once at startup and pass around via dependency injection.
    The singleton is available via module-level ``get_crypto()``.

    Usage example
    ─────────────
        crypto = get_crypto()

        # At connection-create time:
        dek = crypto.generate_dek()
        encrypted = crypto.encrypt_connection(
            {"host": "10.0.0.5", "database_name": "his", "username": "ro", "password": "s3cr3t"},
            dek,
        )
        key_id = crypto.wrap_dek(dek, org_id="org-uuid-here")
        _zero_bytes(dek)          # ← zero immediately after wrapping

        # At query time:
        dek2 = crypto.unwrap_dek(key_id, org_id="org-uuid-here")
        plaintext = crypto.decrypt_connection(encrypted, dek2)
        _zero_bytes(dek2)         # ← zero immediately after decryption
    """

    def __init__(
        self,
        *,
        master_key_b64: Optional[str] = None,
        vault_client=None,                        # hvac.Client or VaultClient wrapper
        vault_transit_mount: str = "transit",
    ):
        self._vault = vault_client
        self._transit_mount = vault_transit_mount
        self._master_key: Optional[bytes] = None

        if vault_client is None:
            if not master_key_b64:
                raise ValueError(
                    "Either vault_client or MASTER_ENCRYPTION_KEY must be provided "
                    "to CredentialCrypto."
                )
            raw = _b64_decode(master_key_b64)
            if len(raw) != 32:
                raise ValueError(
                    f"MASTER_ENCRYPTION_KEY must be exactly 32 bytes when base64-decoded; "
                    f"got {len(raw)} bytes."
                )
            self._master_key = raw
            logger.info("CredentialCrypto: using local HKDF key derivation")
        else:
            logger.info(
                "CredentialCrypto: using Vault transit mount '%s'", vault_transit_mount
            )

    # ── DEK generation ────────────────────────────────────────────────────────

    def generate_dek(self) -> bytearray:
        """Return a fresh cryptographically random 256-bit DEK as a mutable bytearray."""
        return bytearray(os.urandom(32))

    # ── DEK wrap / unwrap ─────────────────────────────────────────────────────

    def wrap_dek(self, dek: bytearray, org_id: str) -> str:
        """
        Encrypt a DEK under the org's KEK.
        Returns an opaque string safe to store in the database.
        Vault ciphertexts begin with "vault:"; local ones are plain base64.
        """
        if self._vault is not None:
            return self._vault_wrap(dek, org_id)
        return _local_wrap_dek(dek, self._master_key, org_id)  # type: ignore[arg-type]

    def unwrap_dek(self, key_id: str, org_id: str) -> bytearray:
        """
        Decrypt a stored key_id back to the raw DEK bytearray.
        **Caller must call _zero_bytes(dek) when done.**
        """
        if key_id.startswith("vault:"):
            return self._vault_unwrap(key_id, org_id)
        return _local_unwrap_dek(key_id, self._master_key, org_id)  # type: ignore[arg-type]

    # ── Vault transit helpers ─────────────────────────────────────────────────

    def _vault_wrap(self, dek: bytearray, org_id: str) -> str:
        """Encrypt DEK via Vault transit.  Key ring is named 'hiva-org-{org_id}'."""
        try:
            plaintext_b64 = _b64_encode(bytes(dek))
            # Ensure the transit key exists (no-op if already exists)
            try:
                self._vault._client.secrets.transit.create_key(  # type: ignore[union-attr]
                    name=f"hiva-org-{org_id}",
                    mount_point=self._transit_mount,
                )
            except Exception:
                pass  # Key likely already exists

            resp = self._vault._client.secrets.transit.encrypt_data(  # type: ignore[union-attr]
                name=f"hiva-org-{org_id}",
                plaintext=plaintext_b64,
                mount_point=self._transit_mount,
            )
            return resp["data"]["ciphertext"]  # "vault:v1:..."
        except Exception as exc:
            raise RuntimeError("Vault DEK wrap failed") from exc

    def _vault_unwrap(self, ciphertext: str, org_id: str) -> bytearray:
        """Decrypt a Vault-wrapped DEK."""
        try:
            resp = self._vault._client.secrets.transit.decrypt_data(  # type: ignore[union-attr]
                name=f"hiva-org-{org_id}",
                ciphertext=ciphertext,
                mount_point=self._transit_mount,
            )
            return bytearray(_b64_decode(resp["data"]["plaintext"]))
        except Exception as exc:
            raise RuntimeError("Vault DEK unwrap failed") from exc

    # ── Per-field encryption / decryption ────────────────────────────────────

    def encrypt_field(self, plaintext: str, dek: bytearray) -> str:
        """AES-256-GCM encrypt one credential field."""
        return _gcm_encrypt(plaintext, dek)

    def decrypt_field(self, ciphertext_b64: str, dek: bytearray) -> str:
        """AES-256-GCM decrypt one credential field."""
        return _gcm_decrypt(ciphertext_b64, dek)

    def encrypt_connection(
        self, fields: Dict[str, str], dek: bytearray
    ) -> Dict[str, str]:
        """
        Encrypt all supplied fields with the given DEK.
        Returns a dict with the same keys, values replaced by ciphertext strings.
        """
        return {k: _gcm_encrypt(v, dek) for k, v in fields.items() if v is not None}

    def decrypt_connection(
        self, encrypted: Dict[str, str], dek: bytearray
    ) -> Dict[str, str]:
        """
        Decrypt a dict of ciphertext values.
        **Zero dek immediately after calling this.**
        """
        return {k: _gcm_decrypt(v, dek) for k, v in encrypted.items()}


# ── Module-level singleton ────────────────────────────────────────────────────

_crypto_instance: Optional[CredentialCrypto] = None


def init_crypto(
    master_key_b64: Optional[str] = None,
    vault_client=None,
    vault_transit_mount: str = "transit",
) -> CredentialCrypto:
    """Initialise the global CredentialCrypto singleton.  Call once at startup."""
    global _crypto_instance
    _crypto_instance = CredentialCrypto(
        master_key_b64=master_key_b64,
        vault_client=vault_client,
        vault_transit_mount=vault_transit_mount,
    )
    return _crypto_instance


def get_crypto() -> CredentialCrypto:
    """Return the initialised singleton.  Raises RuntimeError if not yet init'd."""
    if _crypto_instance is None:
        raise RuntimeError(
            "CredentialCrypto not initialised.  Call init_crypto() during app startup."
        )
    return _crypto_instance
