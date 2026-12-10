"""Start console programs without a console window on Windows (#0410).

The desktop shell starts the backend with no console, so Windows opens a new,
visible one for every console program the backend starts (the Codex CLI, the
decoder's Java). Spread :data:`NO_WINDOW` into each subprocess call.
"""

from __future__ import annotations

import subprocess
import sys
from typing import Any

NO_WINDOW: dict[str, Any] = {}
if sys.platform == "win32":
    NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW}
