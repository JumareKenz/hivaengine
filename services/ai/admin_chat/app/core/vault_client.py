"""
HashiCorp Vault client for secret management.
Retrieves JWT signing keys, Telegram tokens, Redis creds, and per-state Groq API keys.
Uses AppRole authentication with automatic token renewal.
"""
import time
import logging
import threading
from typing import Optional, Dict, Any

import hvac
import hvac.exceptions

logger = logging.getLogger("hiva.vault")


class VaultClient:
    """
    HashiCorp Vault KV v2 client with AppRole auth, caching, and graceful fallback.

    Failure modes handled:
    - Vault unreachable at init: raises, caller must handle
    - Vault unreachable at read: returns cached value if fresh enough
    - Token expired: re-authenticates via AppRole
    - Secret not found: raises KeyError, no silent fallback
    """

    CACHE_MAX_STALE_SECONDS = 3600  # 1 hour max staleness for cached secrets
    RETRY_ATTEMPTS = 3
    RETRY_BACKOFF_BASE = 0.5  # seconds; exponential: 0.5, 1.0, 2.0

    def __init__(self, vault_url: str, role_id: str, secret_id: str, mount_point: str = "secret"):
        self._vault_url = vault_url
        self._role_id = role_id
        self._secret_id = secret_id
        self._mount_point = mount_point
        self._client: Optional[hvac.Client] = None
        self._token_expiry: float = 0.0
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

        self._authenticate()

    def _authenticate(self):
        """Authenticate with Vault using AppRole. Retries with backoff."""
        last_error = None
        for attempt in range(self.RETRY_ATTEMPTS):
            try:
                client = hvac.Client(url=self._vault_url)
                auth_response = client.auth.approle.login(
                    role_id=self._role_id,
                    secret_id=self._secret_id,
                )
                client.token = auth_response["auth"]["client_token"]
                lease_duration = auth_response["auth"].get("lease_duration", 3600)
                self._token_expiry = time.time() + lease_duration - 60  # renew 60s early
                self._client = client
                logger.info("Vault authenticated successfully via AppRole")
                return
            except Exception as e:
                last_error = e
                wait = self.RETRY_BACKOFF_BASE * (2 ** attempt)
                logger.warning(
                    "Vault auth attempt %d/%d failed: %s (retrying in %.1fs)",
                    attempt + 1, self.RETRY_ATTEMPTS, e, wait,
                )
                time.sleep(wait)

        raise ConnectionError(f"Vault authentication failed after {self.RETRY_ATTEMPTS} attempts: {last_error}")

    def _ensure_authenticated(self):
        """Re-authenticate if token is expired or about to expire."""
        if time.time() >= self._token_expiry:
            logger.info("Vault token expired or near expiry, re-authenticating")
            self._authenticate()

    def _read_secret(self, path: str) -> Dict[str, Any]:
        """Read a secret from Vault KV v2 with retry and cache fallback."""
        last_error = None
        for attempt in range(self.RETRY_ATTEMPTS):
            try:
                self._ensure_authenticated()
                response = self._client.secrets.kv.v2.read_secret_version(
                    path=path,
                    mount_point=self._mount_point,
                )
                data = response["data"]["data"]
                version = response["data"]["metadata"]["version"]

                with self._lock:
                    self._cache[path] = {
                        "data": data,
                        "version": version,
                        "fetched_at": time.time(),
                    }
                return data
            except hvac.exceptions.InvalidPath:
                raise KeyError(f"Secret not found at path: {self._mount_point}/{path}")
            except Exception as e:
                last_error = e
                wait = self.RETRY_BACKOFF_BASE * (2 ** attempt)
                logger.warning(
                    "Vault read '%s' attempt %d/%d failed: %s",
                    path, attempt + 1, self.RETRY_ATTEMPTS, e,
                )
                if attempt < self.RETRY_ATTEMPTS - 1:
                    time.sleep(wait)

        # All retries failed: try cache
        with self._lock:
            cached = self._cache.get(path)
        if cached and (time.time() - cached["fetched_at"]) < self.CACHE_MAX_STALE_SECONDS:
            logger.warning(
                "Vault unavailable, returning cached secret for '%s' (age: %.0fs)",
                path, time.time() - cached["fetched_at"],
            )
            return cached["data"]

        raise ConnectionError(
            f"Vault read failed after {self.RETRY_ATTEMPTS} attempts and no fresh cache: {last_error}"
        )

    def get_jwt_secret(self, path: str = "hiva/jwt") -> str:
        """Retrieve the active JWT signing key from Vault."""
        data = self._read_secret(path)
        secret = data.get("secret_key")
        if not secret:
            raise KeyError(f"'secret_key' not found in Vault path '{path}'")
        return secret

    def rotate_jwt_secret(self, new_secret: str, path: str = "hiva/jwt") -> bool:
        """
        Atomic rotation: write new secret version to Vault.
        Old versions remain accessible for token validation during rollover.
        """
        try:
            self._ensure_authenticated()
            self._client.secrets.kv.v2.create_or_update_secret(
                path=path,
                secret={"secret_key": new_secret},
                mount_point=self._mount_point,
            )
            # Invalidate cache
            with self._lock:
                self._cache.pop(path, None)
            logger.info("JWT secret rotated at path '%s'", path)
            return True
        except Exception as e:
            logger.error("JWT secret rotation failed: %s", e)
            return False

    def get_secret_version(self, path: str = "hiva/jwt") -> int:
        """Get current secret version for cache invalidation."""
        with self._lock:
            cached = self._cache.get(path)
        if cached:
            return cached["version"]

        # Force a read to populate cache
        self._read_secret(path)
        with self._lock:
            return self._cache[path]["version"]

    def get_telegram_token(self, path: str = "hiva/telegram") -> str:
        """Retrieve Telegram bot token from Vault."""
        data = self._read_secret(path)
        token = data.get("bot_token")
        if not token:
            raise KeyError(f"'bot_token' not found in Vault path '{path}'")
        return token

    def get_redis_url(self, path: str = "hiva/redis") -> str:
        """Retrieve Redis connection URL from Vault."""
        data = self._read_secret(path)
        url = data.get("url")
        if not url:
            raise KeyError(f"'url' not found in Vault path '{path}'")
        return url

    def get_groq_key(self, state_code: str, path_prefix: str = "hiva/groq") -> str:
        """Retrieve per-state Groq API key from Vault."""
        path = f"{path_prefix}/{state_code}"
        data = self._read_secret(path)
        key = data.get("api_key")
        if not key:
            raise KeyError(f"'api_key' not found in Vault path '{path}'")
        return key

    @property
    def is_authenticated(self) -> bool:
        return self._client is not None and self._client.is_authenticated()

    def health_check(self) -> Dict[str, Any]:
        """Return Vault connection health for /health endpoint."""
        try:
            self._ensure_authenticated()
            status = self._client.sys.read_health_status(method="GET")
            return {
                "connected": True,
                "sealed": status.get("sealed", False),
                "version": status.get("version", "unknown"),
            }
        except Exception as e:
            return {"connected": False, "error": str(e)}


# Module-level singleton, initialized lazily from config
_vault_client: Optional[VaultClient] = None


def get_vault_client() -> Optional[VaultClient]:
    """Get the initialized Vault client singleton."""
    return _vault_client


def initialize_vault(vault_url: str, role_id: str, secret_id: str, mount_point: str = "secret") -> VaultClient:
    """Initialize the global Vault client. Called once at startup."""
    global _vault_client
    _vault_client = VaultClient(vault_url, role_id, secret_id, mount_point)
    return _vault_client
