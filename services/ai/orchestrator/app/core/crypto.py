"""
Encrypts secrets stored in connections.secret_encrypted (app/models/connection.py). Deliberately
simple — Fernet (AES-128-CBC + HMAC, authenticated) with a single symmetric key from settings —
matching the threat model of "don't store API tokens in plaintext," not attempting to replicate
admin_chat's full CredentialCrypto/Vault setup for a table that doesn't hold DB credentials, just
lighter-weight secrets like REST API bearer tokens.

CONNECTION_CRYPTO_KEY must be a Fernet key (32 url-safe base64-encoded bytes). Generate with:
    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""

from cryptography.fernet import Fernet

from app.core.config import settings


class ConnectionCrypto:
    def __init__(self, key: str | None = None) -> None:
        key = key or settings.CONNECTION_CRYPTO_KEY
        if not key:
            raise RuntimeError(
                "CONNECTION_CRYPTO_KEY is not configured — cannot encrypt/decrypt connection secrets."
            )
        self._fernet = Fernet(key.encode() if isinstance(key, str) else key)

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, ciphertext: str) -> str:
        return self._fernet.decrypt(ciphertext.encode()).decode()


_crypto: ConnectionCrypto | None = None


def get_connection_crypto() -> ConnectionCrypto:
    global _crypto
    if _crypto is None:
        _crypto = ConnectionCrypto()
    return _crypto
