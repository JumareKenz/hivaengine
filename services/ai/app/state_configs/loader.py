"""
State configuration loader.

Loads JSON configs for state-specific behavior.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

CONFIG_DIR = Path(__file__).parent


@dataclass
class StateConfig:
    """Configuration for a state chatbot."""

    # Required
    state_id: str
    display_name: str

    # Optional customizations
    greeting_message: Optional[str] = None
    refusal_message: Optional[str] = None
    contact_info: Optional[str] = None

    # Evidence thresholds (use defaults if not specified)
    min_evidence_score: float = 0.3
    min_evidence_count: int = 1

    # Allowed topics/services (empty = all allowed)
    allowed_topics: list[str] = field(default_factory=list)

    # State-specific instructions for LLM
    custom_instructions: Optional[str] = None

    @classmethod
    def from_dict(cls, data: dict) -> "StateConfig":
        """Create from dictionary."""
        return cls(
            state_id=data["state_id"],
            display_name=data["display_name"],
            greeting_message=data.get("greeting_message"),
            refusal_message=data.get("refusal_message"),
            contact_info=data.get("contact_info"),
            min_evidence_score=data.get("min_evidence_score", 0.3),
            min_evidence_count=data.get("min_evidence_count", 1),
            allowed_topics=data.get("allowed_topics", []),
            custom_instructions=data.get("custom_instructions"),
        )

    def get_greeting(self) -> str:
        """Get greeting message with fallback."""
        if self.greeting_message:
            return self.greeting_message
        return (
            f"Hello! Welcome to {self.display_name} support. "
            "I can help you with enrollment, benefits, and policy information. "
            "How can I assist you today?"
        )

    def get_refusal(self, reason: str = "") -> str:
        """Get refusal message with fallback."""
        base = self.refusal_message or (
            f"I don't have enough information to answer this question accurately. "
        )
        if self.contact_info:
            base += f" For assistance, please contact: {self.contact_info}"
        elif reason:
            base += f" {reason}"
        return base


# Cache loaded configs
_config_cache: dict[str, StateConfig] = {}


def load_state_config(state_id: str) -> Optional[StateConfig]:
    """
    Load configuration for a state.

    Looks for: state_configs/{state_id}.json

    Returns None if no config file exists (uses defaults).
    """
    if state_id in _config_cache:
        return _config_cache[state_id]

    config_path = CONFIG_DIR / f"{state_id}.json"

    if not config_path.exists():
        logger.debug(f"No config file for {state_id}, using defaults")
        return None

    try:
        with open(config_path, "r") as f:
            data = json.load(f)

        # Ensure state_id matches
        data["state_id"] = state_id

        config = StateConfig.from_dict(data)
        _config_cache[state_id] = config

        logger.info(f"Loaded config for {state_id}: {config.display_name}")
        return config

    except Exception as e:
        logger.error(f"Error loading config for {state_id}: {e}")
        return None


def get_all_state_configs() -> dict[str, StateConfig]:
    """Load all available state configs."""
    configs = {}

    for config_file in CONFIG_DIR.glob("*.json"):
        state_id = config_file.stem
        config = load_state_config(state_id)
        if config:
            configs[state_id] = config

    return configs
