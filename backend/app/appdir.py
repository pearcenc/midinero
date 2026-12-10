"""Where a bundled app keeps its data (story #0311).

`app/config.py` resolves its `.env` from its own file location — `parents[2]`,
the repository root. In a bundle that path is *inside* the application bundle:
not writable, not where a user's configuration belongs, and on macOS not even
preserved across an upgrade. So there are two ways configuration and data reach
this app, and this module is the second one.

| Running as | Database | Decoder artifacts |
|---|---|---|
| a checkout | `midinero.db` beside it | `backend/vendor`, `backend/.build` |
| a bundle | `<app dir>/midinero.db` | the payload's own, read-only (#0313) |

**Which one is in force is not guessed.** `MIDINERO_APP_DIR` names the directory
outright and the desktop launcher sets it (#0313). Without it, the choice is
made by a marker that a bundle cannot accidentally have — the repository's own
`Makefile` beside a `backend/pyproject.toml` — *and* by that directory being
writable, so a checkout copied somewhere read-only falls back rather than
failing at the first write.

The per-user location is the platform's, because a desktop app that invents its
own is one the user cannot find, back up, or delete:

* macOS — `~/Library/Application Support/midinero`
* Windows — `%LOCALAPPDATA%\\midinero`
* everything else — `$XDG_DATA_HOME/midinero`, or `~/.local/share/midinero`

The directory name `midinero` is stable so upgrades find existing data.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

#: The single environment override. The desktop launcher sets it; a test sets it
#: to a `tmp_path` — and because the database under it is then named
#: `midinero.db`, `scripts/disposable_db.py` refuses to let a *test path* open
#: it, which is exactly the guard #0301 built.
APP_DIR_VARIABLE = "MIDINERO_APP_DIR"

#: The directory name under the platform's per-user location.
APPLICATION_NAME = "midinero"

#: The repository root, when this module is running from one.
_REPO_ROOT = Path(__file__).resolve().parents[2]


def platform_directory(
    platform: str | None = None, environment: Mapping[str, str] | None = None
) -> Path:
    """The per-user application directory this platform expects.

    Pure apart from `Path.home()`: the platform and the environment are
    arguments so a test can ask for another system's answer.
    """
    system = sys.platform if platform is None else platform
    env = os.environ if environment is None else environment
    if system == "darwin":
        return Path.home() / "Library" / "Application Support" / APPLICATION_NAME
    if system.startswith("win"):
        local = env.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
        return base / APPLICATION_NAME
    xdg = env.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / APPLICATION_NAME


def is_checkout(root: Path | None = None) -> bool:
    """Whether this process is running from a writable repository checkout.

    Two conditions, and the second is the one that matters for a bundle: the
    repository marker is present **and** the directory can be written to. A
    checkout copied somewhere read-only is not a place to put a database.
    """
    base = _REPO_ROOT if root is None else root
    marker = (base / "Makefile").is_file() and (
        base / "backend" / "pyproject.toml"
    ).is_file()
    return marker and os.access(base, os.W_OK)


def application_directory(environment: Mapping[str, str] | None = None) -> Path:
    """The directory this run keeps its data in. Not created here."""
    env = os.environ if environment is None else environment
    override = env.get(APP_DIR_VARIABLE)
    if override:
        return Path(override).expanduser()
    if is_checkout():
        return _REPO_ROOT
    return platform_directory(environment=env)


def database_path(environment: Mapping[str, str] | None = None) -> Path:
    """The application database. The same name in both modes, deliberately.

    A user who finds `midinero.db` in their application-support directory should
    be able to copy it into a checkout and have it work, and vice versa.
    """
    return application_directory(environment) / "midinero.db"


def decoder_directory(environment: Mapping[str, str] | None = None) -> Path:
    """Where the MS Money decoder's JARs and compiled classes live.

    In a checkout that is `backend/`, which is what `app/mnymoney/config.py` has
    always used. This is the fallback for a bundle whose payload does not carry
    a prebuilt decoder; the desktop shell sets `MIDINERO_DECODER_DIR` to the one
    inside the bundle instead, which is already fetched, digest-verified and
    compiled (#0313), so nothing is written during an import.
    """
    if application_directory(environment) == _REPO_ROOT:
        return _REPO_ROOT / "backend"
    return application_directory(environment) / "decoder"


# ---- the system timezone, resolved once on first run (story #0311) ----------


def system_timezone(
    localtime: Path | None = None, environment: Mapping[str, str] | None = None
) -> str | None:
    """The IANA zone this machine is set to, or ``None`` if it cannot be read.

    A fresh database gets `local_timezone` from the migration default,
    `America/New_York`, which is wrong for almost everyone and silent about it —
    and it is the app's *single date basis*, so the agent and the UI would
    disagree about what day it is. That is bug #0190's condition arriving by a
    new route, which is why first run resolves it rather than leaving it.

    Read from `/etc/localtime`, which on macOS and Linux is a symlink into the
    zoneinfo database, falling back to `TZ`. Returns ``None`` rather than
    guessing — on Windows, or a container with a copied `/etc/localtime` — and
    the caller then keeps the built-in default, which is the honest answer.
    """
    env = os.environ if environment is None else environment
    configured = env.get("TZ", "").strip()
    if configured and _is_zone(configured):
        return configured

    path = Path("/etc/localtime") if localtime is None else localtime
    try:
        resolved = path.resolve()
    except OSError:
        return None
    if not resolved.is_file():
        return None
    parts = resolved.parts
    if "zoneinfo" not in parts:
        return None
    candidate = "/".join(parts[parts.index("zoneinfo") + 1 :])
    return candidate if candidate and _is_zone(candidate) else None


def _is_zone(name: str) -> bool:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError  # noqa: PLC0415

    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError, OSError:
        return False
    return True
