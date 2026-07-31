"""Test bootstrap: puts services/ai on sys.path so `shared.fabric` resolves, exactly the way
every HIVA host's bootstrap does (orchestrator/app/core/bootstrap.py). The package itself is
imported from src/ via an editable install or the src path below."""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
_SERVICES_AI_ROOT = _HERE.parents[3]  # capabilities/hiva_claims_intelligence/tests -> services/ai
_SRC = _HERE.parents[1] / "src"

for path in (str(_SERVICES_AI_ROOT), str(_SRC)):
    if path not in sys.path:
        sys.path.insert(0, path)
