"""
State Configuration Manager - Loads and validates state configs from YAML.
Singleton that provides state lookup and detection from natural language.
"""
import re
from typing import Optional, Dict
from pathlib import Path

import yaml

from app.models.state_models import StateConfig, StateRegistry


class StateConfigManager:
    """Loads state configurations from YAML and provides lookup/detection"""

    _instance: Optional["StateConfigManager"] = None

    def __init__(self):
        self._registry: Optional[StateRegistry] = None
        self._initialized = False
        self._name_to_code: Dict[str, str] = {}

    @classmethod
    def get_instance(cls) -> "StateConfigManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def initialize(self, config_path: Optional[str] = None):
        """Load state configurations from YAML"""
        if self._initialized:
            return

        if config_path is None:
            config_path = str(
                Path(__file__).parent.parent.parent / "config" / "states.yaml"
            )

        with open(config_path, "r") as f:
            raw = yaml.safe_load(f)

        states_raw = raw.get("states", {})
        states: Dict[str, StateConfig] = {}
        for code, data in states_raw.items():
            states[code.lower()] = StateConfig(**data)

        self._registry = StateRegistry(states=states)

        # Build reverse lookup: name/db_filter/capital -> code
        for code, cfg in states.items():
            self._name_to_code[cfg.name.lower()] = code
            self._name_to_code[cfg.db_filter.lower()] = code
            self._name_to_code[cfg.capital.lower()] = code
            self._name_to_code[code] = code

        self._initialized = True

    @property
    def registry(self) -> StateRegistry:
        if not self._registry:
            raise RuntimeError("StateConfigManager not initialized. Call initialize() first.")
        return self._registry

    def get_state(self, code: str) -> Optional[StateConfig]:
        return self.registry.get_state(code.lower())

    def list_states(self):
        return self.registry.list_states()

    def list_codes(self):
        return self.registry.list_codes()

    def detect_state_from_query(self, query: str) -> Optional[str]:
        """Detect state code from natural language query text"""
        query_lower = query.lower()
        # Check longest names first to avoid partial matches
        for name in sorted(self._name_to_code.keys(), key=len, reverse=True):
            pattern = r'\b' + re.escape(name) + r'\b'
            if re.search(pattern, query_lower):
                return self._name_to_code[name]
        return None

    def validate_state_code(self, code: str) -> bool:
        return self.get_state(code) is not None


# Global singleton
state_config_manager = StateConfigManager.get_instance()
