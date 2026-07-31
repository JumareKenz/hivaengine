"""
Makes the repo-local `shared` package importable.

`shared` (services/ai/shared/) is not a pip package — admin_chat and chatbot_platform rely on
however their process happens to be launched relative to it. Rather than assume this service's
uvicorn invocation matches that convention, resolve the path explicitly and insert it once,
at import time, before anything tries `from shared.llm import ...`.

Import this module first, before any `shared.*` import — app/main.py does this on line 1.
"""

import sys
from pathlib import Path

_SERVICES_AI_ROOT = Path(__file__).resolve().parents[3]  # .../services/ai
if str(_SERVICES_AI_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICES_AI_ROOT))

if not (_SERVICES_AI_ROOT / "shared").is_dir():
    raise RuntimeError(
        f"Expected the `shared` package at {_SERVICES_AI_ROOT / 'shared'} — "
        "orchestrator must live at services/ai/orchestrator/ alongside it."
    )
