"""Same bootstrap as hiva-claims-intelligence: services/ai on sys.path for shared.fabric."""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
for path in (str(_HERE.parents[3]), str(_HERE.parents[1] / "src")):
    if path not in sys.path:
        sys.path.insert(0, path)
