"""Shared fixtures for shared/ package tests."""

import sys
from pathlib import Path

# shared/ is imported as a top-level package ("import shared.llm...") by every
# service, which works because each service's app runs with services/ai/ on
# sys.path. Running pytest from inside shared/ directly doesn't get that for
# free, so make sure services/ai/ (the parent of shared/) is importable.
_SERVICES_AI_DIR = Path(__file__).resolve().parents[2]
if str(_SERVICES_AI_DIR) not in sys.path:
    sys.path.insert(0, str(_SERVICES_AI_DIR))
