"""
VaultTransitSigner — RS256 JWT issuance via Vault Transit.

The private key lives inside Vault and never enters process memory.
Port 8400 (chatbot_platform) uses this to issue tokens.
Port 8001 (admin_chat) verifies tokens using the public key PEM only
— no Vault access required for verification.

Signing flow:
  1.  Build JWT header + payload (base64url encoded)
  2.  Call vault transit/sign with pkcs1v15 + sha2-256
      (matches RS256 = RSASSA-PKCS1-v1_5 + SHA-256)
  3.  Strip Vault's "vault:v1:" prefix and convert to base64url
  4.  Return header.payload.signature

Verification flow (done by shared/auth/jwt_provider.JWTProvider.decode_token):
  public_key_pem → jwt.decode(..., algorithms=["RS256"])
"""

import base64
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any
import uuid

import hvac

logger = logging.getLogger(__name__)

# How often to renew the Vault token (80 % of its TTL to give headroom)
_TOKEN_RENEW_FRACTION = 0.8


def _b64url_encode(data: bytes) -> str:
    """Standard base64url encoding without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64_to_b64url(b64: str) -> str:
    """Convert standard base64 → base64url (no padding)."""
    # Vault returns standard base64; JWT needs base64url
    padded = b64 + "=" * (-len(b64) % 4)
    raw = base64.b64decode(padded)
    return _b64url_encode(raw)


class VaultTransitSigner:
    """
    Issues RS256 JWTs by delegating signing to Vault Transit.

    Thread-safe: a background thread renews the Vault token before expiry.
    """

    ALGORITHM = "RS256"
    ACCESS_TOKEN_EXPIRE_MINUTES = 60   # 1 hour
    REFRESH_TOKEN_EXPIRE_HOURS = 24    # 24 hours

    def __init__(
        self,
        vault_addr: str,
        role_id: str,
        secret_id: str,
        transit_key: str = "hiva-jwt-signing",
        cacert: Optional[str] = None,
        issuer: str = "hiva-auth",
        public_key_pem: Optional[str] = None,
    ):
        self.vault_addr = vault_addr
        self._role_id = role_id
        self._secret_id = secret_id
        self.transit_key = transit_key
        self.cacert = cacert
        self.issuer = issuer
        self.public_key_pem = public_key_pem  # for callers that need it
        self._client: Optional[hvac.Client] = None
        self._token_expiry: float = 0.0
        self._lock = threading.Lock()
        self._connect()

    # ------------------------------------------------------------------
    # Connection / authentication
    # ------------------------------------------------------------------

    def _make_client(self) -> hvac.Client:
        verify: Any = self.cacert if self.cacert else True
        return hvac.Client(url=self.vault_addr, verify=verify)

    def _connect(self) -> None:
        """Authenticate via AppRole and store the resulting token."""
        with self._lock:
            client = self._make_client()
            resp = client.auth.approle.login(
                role_id=self._role_id,
                secret_id=self._secret_id,
            )
            token = resp["auth"]["client_token"]
            ttl: int = resp["auth"]["lease_duration"]  # seconds
            client.token = token
            self._client = client
            self._token_expiry = time.monotonic() + ttl * _TOKEN_RENEW_FRACTION
            logger.info(
                "Vault AppRole authenticated (ttl=%ss, transit_key=%s)",
                ttl, self.transit_key,
            )

    def _ensure_client(self) -> hvac.Client:
        """Return a live client, re-authenticating if the token is near expiry."""
        if time.monotonic() >= self._token_expiry:
            logger.info("Vault token near expiry — re-authenticating")
            self._connect()
        return self._client  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def create_access_token(
        self,
        user_id: str,
        org_id: str,
        org_role: str,
        org_name: str = "",
        state_code: Optional[str] = None,
        extra_claims: Optional[Dict[str, Any]] = None,
        extra_roles: Optional[list] = None,
        expires_delta: Optional[timedelta] = None,
    ) -> str:
        """
        Issue a signed RS256 access token.

        Claims follow the shared/auth convention so JWTProvider.decode_token()
        can parse them on Port 8001 without modification.

        `extra_roles` appends additional entries to the `roles` claim alongside `org_role` (e.g.
        "phi_reidentify" — a narrower grant than org_admin, see
        chatbot_platform/app/models/organization.py's `can_reidentify_phi`) — kept separate from
        `extra_claims` because that dict only fills in keys not already present in `payload`, and
        `roles` always is.
        """
        now = datetime.now(timezone.utc)
        exp = now + (
            expires_delta or timedelta(minutes=self.ACCESS_TOKEN_EXPIRE_MINUTES)
        )

        payload: Dict[str, Any] = {
            "sub": user_id,
            "iss": self.issuer,
            "iat": int(now.timestamp()),
            "exp": int(exp.timestamp()),
            "jti": str(uuid.uuid4()),
            "type": "access",
            # Agency-specific claims consumed by Port 8001's OrgUser dependency
            "org_id": org_id,
            "org_role": org_role,
            "org_name": org_name,
            # shared/auth TokenData fields
            "roles": [org_role] + (extra_roles or []),
        }
        if state_code:
            payload["state_code"] = state_code.upper()
        if extra_claims:
            for k, v in extra_claims.items():
                if k not in payload:
                    payload[k] = v

        return self._sign_jwt({"alg": self.ALGORITHM, "typ": "JWT"}, payload)

    def create_refresh_token(self, user_id: str) -> str:
        """Issue a minimal refresh token (signed by Vault Transit)."""
        now = datetime.now(timezone.utc)
        exp = now + timedelta(hours=self.REFRESH_TOKEN_EXPIRE_HOURS)
        payload = {
            "sub": user_id,
            "iss": self.issuer,
            "iat": int(now.timestamp()),
            "exp": int(exp.timestamp()),
            "jti": str(uuid.uuid4()),
            "type": "refresh",
        }
        return self._sign_jwt({"alg": self.ALGORITHM, "typ": "JWT"}, payload)

    # ------------------------------------------------------------------
    # Internal signing
    # ------------------------------------------------------------------

    def _sign_jwt(self, header: dict, payload: dict) -> str:
        """
        Build a JWT by signing header+payload through Vault Transit.

        RS256 = RSASSA-PKCS1-v1_5 with SHA-256.
        Vault Transit maps to signature_algorithm=pkcs1v15 + hash_algorithm=sha2-256.
        """
        header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode())
        payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode())
        signing_input = f"{header_b64}.{payload_b64}"

        # Vault Transit expects base64-encoded (standard) input
        input_b64 = base64.b64encode(signing_input.encode()).decode()

        client = self._ensure_client()
        response = client.secrets.transit.sign_data(
            name=self.transit_key,
            hash_input=input_b64,
            hash_algorithm="sha2-256",
            signature_algorithm="pkcs1v15",
            prehashed=False,
        )

        # Vault returns "vault:v1:<base64-signature>"
        raw_sig: str = response["data"]["signature"]
        sig_b64: str = raw_sig.split(":", 2)[-1]   # strip "vault:v1:"
        sig_b64url = _b64_to_b64url(sig_b64)

        return f"{signing_input}.{sig_b64url}"

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------

    def health_check(self) -> Dict[str, Any]:
        """Verify Vault connectivity and signing key availability."""
        try:
            client = self._ensure_client()
            key_info = client.secrets.transit.read_key(name=self.transit_key)
            return {
                "vault_connected": True,
                "transit_key": self.transit_key,
                "key_version": key_info["data"]["latest_version"],
                "key_type": key_info["data"]["type"],
            }
        except Exception as exc:
            logger.error("Vault health check failed: %s", exc)
            return {"vault_connected": False, "error": str(exc)}


# ------------------------------------------------------------------
# Module-level factory — configured once at service startup
# ------------------------------------------------------------------

_signer: Optional[VaultTransitSigner] = None


def configure_vault_signer(
    vault_addr: Optional[str] = None,
    role_id: Optional[str] = None,
    secret_id: Optional[str] = None,
    transit_key: str = "hiva-jwt-signing",
    cacert: Optional[str] = None,
    public_key_pem: Optional[str] = None,
    issuer: str = "hiva-auth",
) -> VaultTransitSigner:
    """
    Initialize the module-level signer from explicit args or environment variables.

    Environment variables (used when args are None):
      VAULT_ADDR, VAULT_ROLE_ID, VAULT_SECRET_ID, VAULT_CACERT
    """
    global _signer
    addr = vault_addr or os.environ["VAULT_ADDR"]
    rid = role_id or os.environ["VAULT_ROLE_ID"]
    sid = secret_id or os.environ["VAULT_SECRET_ID"]
    cert = cacert or os.environ.get("VAULT_CACERT")

    _signer = VaultTransitSigner(
        vault_addr=addr,
        role_id=rid,
        secret_id=sid,
        transit_key=transit_key,
        cacert=cert,
        issuer=issuer,
        public_key_pem=public_key_pem,
    )
    return _signer


def get_vault_signer() -> VaultTransitSigner:
    """Return the configured signer; raises if not yet initialised."""
    if _signer is None:
        raise RuntimeError(
            "VaultTransitSigner not configured. "
            "Call configure_vault_signer() at application startup."
        )
    return _signer
