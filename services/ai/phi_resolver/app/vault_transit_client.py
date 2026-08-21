"""
VaultTransitClient — generic AppRole-authenticated access to Vault's Transit secrets engine.

Copied verbatim from shared/auth/vault_transit_client.py (this service is deliberately standalone
— it does not depend on the shared/ package at all, keeping its own dependency footprint small and
self-contained for a security-sensitive component; see this service's own README for why). Fully
self-contained already in the original (only `hvac`), so nothing else needed adjusting.
"""

import logging
import threading
import time
from typing import Optional

import hvac

logger = logging.getLogger(__name__)

_TOKEN_RENEW_FRACTION = 0.8


class VaultTransitClient:
    """Thread-safe: re-authenticates via AppRole before the Vault token expires."""

    def __init__(
        self,
        vault_addr: str,
        role_id: str,
        secret_id: str,
        *,
        mount_point: str = "transit",
        cacert: Optional[str] = None,
    ):
        self.vault_addr = vault_addr
        self.mount_point = mount_point
        self._role_id = role_id
        self._secret_id = secret_id
        self._cacert = cacert
        self._client: Optional[hvac.Client] = None
        self._token_expiry: float = 0.0
        self._lock = threading.Lock()
        self._connect()

    def _make_client(self) -> hvac.Client:
        verify = self._cacert if self._cacert else True
        return hvac.Client(url=self.vault_addr, verify=verify)

    def _connect(self) -> None:
        with self._lock:
            client = self._make_client()
            resp = client.auth.approle.login(role_id=self._role_id, secret_id=self._secret_id)
            token = resp["auth"]["client_token"]
            ttl: int = resp["auth"]["lease_duration"]
            client.token = token
            self._client = client
            self._token_expiry = time.monotonic() + ttl * _TOKEN_RENEW_FRACTION
            logger.info("Vault AppRole authenticated for transit client (ttl=%ss)", ttl)

    def _ensure_client(self) -> hvac.Client:
        if time.monotonic() >= self._token_expiry:
            logger.info("Vault token near expiry — re-authenticating (transit client)")
            self._connect()
        return self._client  # type: ignore[return-value]

    def create_key_if_absent(self, key_name: str) -> None:
        client = self._ensure_client()
        try:
            client.secrets.transit.create_key(name=key_name, mount_point=self.mount_point)
        except Exception:  # noqa: BLE001 — hvac raises on "already exists" too; idempotent either way
            pass

    def encrypt(self, key_name: str, plaintext_b64: str) -> str:
        """Returns Vault's ciphertext string (e.g. "vault:v1:...") — opaque, safe for DB storage."""
        client = self._ensure_client()
        resp = client.secrets.transit.encrypt_data(
            name=key_name, plaintext=plaintext_b64, mount_point=self.mount_point
        )
        return resp["data"]["ciphertext"]

    def decrypt(self, key_name: str, ciphertext: str) -> str:
        """Returns the base64-encoded plaintext exactly as encrypt() was given it."""
        client = self._ensure_client()
        resp = client.secrets.transit.decrypt_data(
            name=key_name, ciphertext=ciphertext, mount_point=self.mount_point
        )
        return resp["data"]["plaintext"]

    def health_check(self) -> dict:
        try:
            client = self._ensure_client()
            client.sys.read_health_status(method="GET")
            return {"vault_connected": True}
        except Exception as exc:  # noqa: BLE001
            return {"vault_connected": False, "error": str(exc)}


_transit_client: Optional[VaultTransitClient] = None


def configure_vault_transit_client(
    vault_addr: str, role_id: str, secret_id: str, *, mount_point: str = "transit", cacert: Optional[str] = None
) -> VaultTransitClient:
    global _transit_client
    _transit_client = VaultTransitClient(vault_addr, role_id, secret_id, mount_point=mount_point, cacert=cacert)
    return _transit_client


def get_vault_transit_client() -> Optional[VaultTransitClient]:
    """Returns None (not a raise) when never configured — callers use this to decide whether Vault
    or the local-HKDF fallback is active, matching CredentialCrypto's own `vault_client is None`
    dispatch rather than forcing every caller through a try/except."""
    return _transit_client
