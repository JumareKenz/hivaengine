"""
State configuration system.

Adding a new state is a config-only change:
1. Create state_configs/{state_id}.json
2. Add state to registry in state_kb/registry.py
3. Create one-line router in api/v1/states/{state_id}.py

No other code changes required.
"""

from app.state_configs.loader import StateConfig, load_state_config, get_all_state_configs

__all__ = ["StateConfig", "load_state_config", "get_all_state_configs"]
