"""
Key Manager - RSA Key Rotation and Storage

Manages RSA key pairs for JWT signing with support for:
- Key generation
- Key rotation with dual-key acceptance
- Key storage (file-based, with Docker Secrets support)
- Key metadata tracking
"""

import os
import logging
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, Tuple
from pathlib import Path
import json

from .jwt_provider import JWTProvider

logger = logging.getLogger(__name__)


class KeyMetadata:
    """Metadata for tracking key lifecycle"""
    
    def __init__(
        self,
        key_id: str,
        created_at: datetime,
        rotated_at: Optional[datetime] = None,
        retired_at: Optional[datetime] = None,
        key_size: int = 2048
    ):
        self.key_id = key_id
        self.created_at = created_at
        self.rotated_at = rotated_at
        self.retired_at = retired_at
        self.key_size = key_size
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "key_id": self.key_id,
            "created_at": self.created_at.isoformat(),
            "rotated_at": self.rotated_at.isoformat() if self.rotated_at else None,
            "retired_at": self.retired_at.isoformat() if self.retired_at else None,
            "key_size": self.key_size
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "KeyMetadata":
        return cls(
            key_id=data["key_id"],
            created_at=datetime.fromisoformat(data["created_at"]),
            rotated_at=datetime.fromisoformat(data["rotated_at"]) if data.get("rotated_at") else None,
            retired_at=datetime.fromisoformat(data["retired_at"]) if data.get("retired_at") else None,
            key_size=data.get("key_size", 2048)
        )


class KeyManager:
    """
    Manages RSA keys for JWT signing.
    
    Supports:
    - File-based key storage
    - Docker Secrets integration
    - Automatic key rotation
    - Dual-key acceptance during rotation
    
    Key naming convention:
    - jwt-private.pem: Current signing key
    - jwt-public.pem: Current verification key
    - jwt-public-previous.pem: Previous key (rotation window)
    - jwt-metadata.json: Key metadata
    """
    
    # Default paths (can be overridden)
    DEFAULT_KEYS_DIR = "/opt/hiva/keys"
    PRIVATE_KEY_FILE = "jwt-private.pem"
    PUBLIC_KEY_FILE = "jwt-public.pem"
    PREVIOUS_PUBLIC_KEY_FILE = "jwt-public-previous.pem"
    METADATA_FILE = "jwt-metadata.json"
    
    # Rotation settings
    ROTATION_WINDOW_HOURS = 25  # Accept old keys for 25 hours (covers 24h refresh)
    
    def __init__(
        self,
        keys_dir: Optional[str] = None,
        docker_secrets_dir: Optional[str] = "/run/secrets",
        auto_load: bool = True
    ):
        """
        Initialize key manager.
        
        Args:
            keys_dir: Directory for key storage (default: /opt/hiva/keys)
            docker_secrets_dir: Docker secrets directory
            auto_load: Automatically load keys on init
        """
        self.keys_dir = Path(keys_dir or self.DEFAULT_KEYS_DIR)
        self.docker_secrets_dir = Path(docker_secrets_dir)
        self.keys_dir.mkdir(parents=True, exist_ok=True)
        
        self._private_key: Optional[str] = None
        self._public_key: Optional[str] = None
        self._previous_public_key: Optional[str] = None
        self._metadata: Optional[KeyMetadata] = None
        
        if auto_load:
            self.load_keys()
    
    def load_keys(self) -> bool:
        """
        Load keys from storage.
        
        Tries in order:
        1. Docker Secrets
        2. File system (keys_dir)
        3. Environment variables
        
        Returns:
            True if keys loaded successfully
        """
        # Try Docker Secrets first
        if self._load_from_docker_secrets():
            logger.info("Loaded keys from Docker Secrets")
            return True
        
        # Try file system
        if self._load_from_files():
            logger.info("Loaded keys from file system")
            return True
        
        # Try environment variables
        if self._load_from_env():
            logger.info("Loaded keys from environment variables")
            return True
        
        logger.warning("No keys found - JWT signing unavailable")
        return False
    
    def _load_from_docker_secrets(self) -> bool:
        """Load keys from Docker Secrets"""
        private_path = self.docker_secrets_dir / self.PRIVATE_KEY_FILE
        public_path = self.docker_secrets_dir / self.PUBLIC_KEY_FILE
        previous_path = self.docker_secrets_dir / self.PREVIOUS_PUBLIC_KEY_FILE
        
        if private_path.exists() and public_path.exists():
            self._private_key = private_path.read_text()
            self._public_key = public_path.read_text()
            if previous_path.exists():
                self._previous_public_key = previous_path.read_text()
            return True
        return False
    
    def _load_from_files(self) -> bool:
        """Load keys from file system"""
        private_path = self.keys_dir / self.PRIVATE_KEY_FILE
        public_path = self.keys_dir / self.PUBLIC_KEY_FILE
        previous_path = self.keys_dir / self.PREVIOUS_PUBLIC_KEY_FILE
        metadata_path = self.keys_dir / self.METADATA_FILE
        
        if private_path.exists() and public_path.exists():
            self._private_key = private_path.read_text()
            self._public_key = public_path.read_text()
            if previous_path.exists():
                self._previous_public_key = previous_path.read_text()
            
            # Load metadata
            if metadata_path.exists():
                try:
                    data = json.loads(metadata_path.read_text())
                    self._metadata = KeyMetadata.from_dict(data)
                except Exception as e:
                    logger.warning(f"Failed to load key metadata: {e}")
            
            return True
        return False
    
    def _load_from_env(self) -> bool:
        """Load keys from environment variables"""
        private_key = os.getenv("JWT_PRIVATE_KEY")
        public_key = os.getenv("JWT_PUBLIC_KEY")
        previous_public_key = os.getenv("JWT_PREVIOUS_PUBLIC_KEY")
        
        if private_key and public_key:
            self._private_key = private_key
            self._public_key = public_key
            if previous_public_key:
                self._previous_public_key = previous_public_key
            return True
        return False
    
    def generate_and_save_keys(self, key_size: int = 2048) -> Tuple[str, str]:
        """
        Generate new RSA key pair and save to storage.
        
        Args:
            key_size: RSA key size (2048 or 4096)
            
        Returns:
            Tuple of (private_key_pem, public_key_pem)
        """
        logger.info(f"Generating new RSA key pair (size={key_size})")
        
        private_pem, public_pem = JWTProvider.generate_key_pair(key_size)
        
        # Save to files
        private_path = self.keys_dir / self.PRIVATE_KEY_FILE
        public_path = self.keys_dir / self.PUBLIC_KEY_FILE
        
        private_path.write_text(private_pem)
        public_path.write_text(public_pem)
        
        # Set restrictive permissions for private key
        os.chmod(private_path, 0o600)
        os.chmod(public_path, 0o644)
        
        # Create metadata
        key_id = self._generate_key_id(public_pem)
        self._metadata = KeyMetadata(
            key_id=key_id,
            created_at=datetime.utcnow(),
            key_size=key_size
        )
        self._save_metadata()
        
        # Update in-memory keys
        self._private_key = private_pem
        self._public_key = public_pem
        
        logger.info(f"Generated and saved new key pair (id={key_id})")
        return private_pem, public_pem
    
    def rotate_keys(self) -> Tuple[str, str]:
        """
        Perform key rotation with zero downtime.
        
        Process:
        1. Save current public key as "previous"
        2. Generate new key pair
        3. Update metadata with rotation timestamp
        4. Services now accept both old and new tokens
        5. After ROTATION_WINDOW_HOURS, remove previous key
        
        Returns:
            Tuple of (new_private_key, new_public_key)
        """
        logger.info("Starting key rotation")
        
        # Save current public key as previous
        if self._public_key:
            previous_path = self.keys_dir / self.PREVIOUS_PUBLIC_KEY_FILE
            previous_path.write_text(self._public_key)
            self._previous_public_key = self._public_key
            logger.info("Saved current public key as previous")
        
        # Generate new keys
        new_private, new_public = self.generate_and_save_keys()
        
        # Update metadata
        if self._metadata:
            self._metadata.rotated_at = datetime.utcnow()
            self._save_metadata()
        
        logger.info("Key rotation complete - dual-key acceptance active")
        return new_private, new_public
    
    def retire_previous_key(self) -> bool:
        """
        Retire the previous key after rotation window.
        
        Should be called after ROTATION_WINDOW_HOURS have passed
        since rotation.
        
        Returns:
            True if key was retired
        """
        if not self._metadata or not self._metadata.rotated_at:
            return False
        
        elapsed = datetime.utcnow() - self._metadata.rotated_at
        if elapsed < timedelta(hours=self.ROTATION_WINDOW_HOURS):
            hours_remaining = (timedelta(hours=self.ROTATION_WINDOW_HOURS) - elapsed).total_seconds() / 3600
            logger.info(f"Previous key still needed for {hours_remaining:.1f} hours")
            return False
        
        # Safe to retire
        previous_path = self.keys_dir / self.PREVIOUS_PUBLIC_KEY_FILE
        if previous_path.exists():
            previous_path.unlink()
            self._previous_public_key = None
            
            if self._metadata:
                self._metadata.retired_at = datetime.utcnow()
                self._save_metadata()
            
            logger.info("Previous key retired successfully")
            return True
        
        return False
    
    def get_jwt_provider(self, issuer: str = "hiva-auth", audience: Optional[str] = None) -> JWTProvider:
        """
        Get configured JWT provider with current keys.
        
        Returns:
            JWTProvider instance ready for signing/verification
        """
        return JWTProvider(
            private_key=self._private_key,
            public_key=self._public_key,
            secondary_public_key=self._previous_public_key,
            issuer=issuer,
            audience=audience
        )
    
    def get_public_key_pem(self) -> Optional[str]:
        """Get current public key in PEM format"""
        return self._public_key
    
    def get_key_info(self) -> Dict[str, Any]:
        """Get information about current keys"""
        info = {
            "has_private_key": self._private_key is not None,
            "has_public_key": self._public_key is not None,
            "has_previous_key": self._previous_public_key is not None,
            "keys_dir": str(self.keys_dir)
        }
        
        if self._metadata:
            info["metadata"] = self._metadata.to_dict()
            
            # Add rotation status
            if self._metadata.rotated_at and not self._metadata.retired_at:
                elapsed = datetime.utcnow() - self._metadata.rotated_at
                remaining = timedelta(hours=self.ROTATION_WINDOW_HOURS) - elapsed
                info["rotation_status"] = {
                    "in_rotation_window": remaining.total_seconds() > 0,
                    "elapsed_hours": elapsed.total_seconds() / 3600,
                    "remaining_hours": max(0, remaining.total_seconds() / 3600)
                }
        
        return info
    
    def _save_metadata(self):
        """Save key metadata to file"""
        if self._metadata:
            metadata_path = self.keys_dir / self.METADATA_FILE
            metadata_path.write_text(json.dumps(self._metadata.to_dict(), indent=2))
    
    def _generate_key_id(self, public_key_pem: str) -> str:
        """Generate a short key ID from public key"""
        import hashlib
        # Use first 16 chars of SHA256 hash
        key_hash = hashlib.sha256(public_key_pem.encode()).hexdigest()
        return key_hash[:16]
    
    def check_key_health(self) -> Dict[str, Any]:
        """
        Check key health and rotation status.
        
        Returns:
            Dict with health status and recommendations
        """
        health = {
            "healthy": True,
            "issues": [],
            "recommendations": []
        }
        
        if not self._public_key:
            health["healthy"] = False
            health["issues"].append("No public key configured")
            health["recommendations"].append("Generate new key pair immediately")
            return health
        
        if not self._private_key:
            health["issues"].append("No private key - can verify but not issue tokens")
        
        if self._metadata:
            age = datetime.utcnow() - self._metadata.created_at
            age_days = age.days
            
            if age_days > 90:
                health["recommendations"].append(
                    f"Key is {age_days} days old - consider rotation"
                )
            
            if self._metadata.rotated_at and not self._metadata.retired_at:
                elapsed = datetime.utcnow() - self._metadata.rotated_at
                if elapsed > timedelta(hours=self.ROTATION_WINDOW_HOURS):
                    health["recommendations"].append(
                        "Rotation window complete - retire previous key"
                    )
        else:
            health["recommendations"].append("No metadata - key age unknown")
        
        return health


# Global instance
key_manager = KeyManager()


def configure_key_manager(
    keys_dir: Optional[str] = None,
    docker_secrets_dir: Optional[str] = "/run/secrets",
    auto_generate: bool = False,
    key_size: int = 2048
) -> KeyManager:
    """
    Configure and initialize the global key manager.
    
    Args:
        keys_dir: Directory for key storage
        docker_secrets_dir: Docker secrets directory
        auto_generate: Generate keys if not found
        key_size: RSA key size if generating
        
    Returns:
        Configured KeyManager instance
    """
    global key_manager
    key_manager = KeyManager(
        keys_dir=keys_dir,
        docker_secrets_dir=docker_secrets_dir,
        auto_load=True
    )
    
    # Auto-generate if requested and no keys found
    if auto_generate and not key_manager._public_key:
        logger.info("Auto-generating keys...")
        key_manager.generate_and_save_keys(key_size)
    
    return key_manager
