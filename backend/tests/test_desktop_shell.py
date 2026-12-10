"""The Electron shell, from the repository's side (story #0312).

`desktop/` is a second pnpm project, which buys it an independent lockfile and
costs it a second copy of two settings. These are the two the repository cannot
let drift: the release cooldown, which is a security policy and not a
preference, and the renderer's web preferences, which are the shell's whole
trust boundary.

The shell's own behaviour — the port, readiness, shutdown, the menu, the link
handling — is checked by launching it, in `desktop/e2e/`. Nothing here mocks
Electron.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DESKTOP = _REPO_ROOT / "desktop"


def _minimum_release_age(workspace: Path) -> int:
    """The cooldown, read without a YAML parser: it is one integer on one line."""
    match = re.search(
        r"^minimumReleaseAge:\s*(\d+)\s*$", workspace.read_text("utf-8"), re.MULTILINE
    )
    assert match, f"no minimumReleaseAge in {workspace}"
    return int(match.group(1))


def test_both_pnpm_projects_are_under_the_same_cooldown() -> None:
    """Two files for one policy is two values that can disagree.

    `docs/supply-chain.md` states one 7-day window for the repository, and
    `pnpm install --frozen-lockfile` is what enforces it in each project — so a
    `desktop/` that quietly lowered its own would pass CI while the document
    said otherwise.
    """
    frontend = _minimum_release_age(_REPO_ROOT / "frontend" / "pnpm-workspace.yaml")
    desktop = _minimum_release_age(_DESKTOP / "pnpm-workspace.yaml")
    assert desktop == frontend == 10080


def test_the_shell_has_no_preload_and_asks_for_no_bridge() -> None:
    """The renderer is a browser pointed at the app, and that is the whole of it.

    The SPA is served over HTTP by the backend the shell starts, so nothing in
    the page needs a privileged channel. A preload script appearing here would
    be the first thing to argue about, which is why its absence is asserted
    rather than assumed.
    """
    sources = sorted((_DESKTOP / "src").glob("*.js"))
    assert sources, "the shell's main process is missing"
    text = "\n".join(path.read_text("utf-8") for path in sources)
    # The option, not the word: both files explain in prose why there is none.
    assert "preload:" not in text
    assert "contextIsolation: true" in text
    assert "nodeIntegration: false" in text
    # `@electron/remote` is the other way a renderer gets main-process reach.
    manifest = json.loads((_DESKTOP / "package.json").read_text("utf-8"))
    dependencies = {
        **manifest.get("dependencies", {}),
        **manifest.get("devDependencies", {}),
    }
    assert "@electron/remote" not in dependencies


def test_the_shell_starts_the_interpreter_and_not_a_launcher() -> None:
    """`uv run` would make the process holding the database a *grandchild*.

    A grandchild survives a kill aimed at the child, holds the SQLite file and
    its WAL, and makes the next launch contend with a process the user cannot
    see — which is the data-loss shape this story exists to prevent.
    """
    backend_js = (_DESKTOP / "src" / "backend.js").read_text("utf-8")
    assert "'uv'" not in backend_js
    assert "uv run" not in backend_js.replace("`uv run`", "")
    assert ".venv" in backend_js
