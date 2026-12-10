"""Paths and pinned artifacts for the self-contained MS Money parser.

The decoder is the one dependency in this repository that is not a Python or npm
package, and until story #0213 it was also the only one whose bytes were not
pinned: five JARs were downloaded at first use with their integrity unverified,
and handed the password to the user's financial file. They are now locked in
``decoder-jars.json`` — the same kind of file as ``backend/uv.lock`` and
``frontend/pnpm-lock.yaml``, and the single place a digest is written.

Where the artifacts live depends on how the app is running:

* **A checkout** resolves them under ``backend/vendor`` and ``backend/.build``,
  both gitignored because they are regenerable, and fetches them on first use.
* **The container image** builds them at *image build time* (``python -m
  app.mnymoney.build``) into those same paths, so the runtime image needs a JRE
  only — no ``javac``, no network to Maven Central, and no write to the
  application directory during a request.

* **A desktop bundle** has no writable directory of its own, so both live under
  the per-user application directory (``app/appdir.py``) and are built on first
  use.

``MIDINERO_DECODER_DIR`` overrides all of it, which is what lets the image place
them where it builds them — and the desktop bundle too (#0313): its payload
carries the verified JARs and the compiled dumper already built, so the shell
points this at a directory **inside the read-only bundle** and nothing is
fetched, compiled or written during an import.

The JVM is found the same way. ``MIDINERO_JAVA`` names the executable, because
a bundle carries its own ``jlink`` image and ``shutil.which("java")`` cannot see
it — a user with no system Java would otherwise get "java not found" from an app
that is carrying one.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import NamedTuple

_PKG = Path(__file__).resolve().parent  # backend/app/mnymoney
_BACKEND = _PKG.parents[1]  # backend/

JAVA_SRC = _PKG / "java"

#: The lockfile. Read once at import; it is committed and changes only with a
#: deliberate version bump.
LOCK = _PKG / "decoder-jars.json"


class Jar(NamedTuple):
    """One pinned decoder artifact: where it comes from and what it must be."""

    path: str
    file: str
    sha256: str
    #: The SPDX licence it is redistributed under. The desktop bundle ships
    #: these JARs (#0313), and `scripts/build_payload.py` refuses to build a
    #: payload that cannot carry the attribution each one requires.
    license: str


def _load_lock() -> tuple[str, list[Jar]]:
    data = json.loads(LOCK.read_text(encoding="utf-8"))
    return data["repository"], [Jar(**entry) for entry in data["jars"]]


MAVEN, JARS = _load_lock()


def _decoder_root() -> Path:
    """Where the fetched JARs and compiled classes live.

    `MIDINERO_DECODER_DIR` still wins, which is what the container image uses.
    Otherwise `app/appdir.py` answers: `backend/` beside a writable checkout,
    and the per-user application directory in a bundle, where the application
    directory is the only writable place there is (#0311).
    """
    override = os.environ.get("MIDINERO_DECODER_DIR")
    if override:
        return Path(override)
    from app import appdir  # noqa: PLC0415 - avoids an import at package load

    return appdir.decoder_directory()


# Download/build locations, gitignored: these are regenerable artifacts.
VENDOR = _decoder_root() / "vendor"
BUILD = _decoder_root() / ".build"


#: The JVM to run the decoder with. The desktop shell sets it to the bundle's
#: own `jlink` image (#0313); unset, `java` is looked up on `PATH` as before.
JAVA_VARIABLE = "MIDINERO_JAVA"


def java_executable() -> str:
    """Which ``java`` the decoder is run with.

    A bundle's JRE is inside the bundle, so it is on nobody's ``PATH``: the
    shell hands the child this variable rather than editing the user's
    environment. Unset — a checkout, the container image — this is the plain
    name and the lookup is the ordinary one.
    """
    configured = os.environ.get(JAVA_VARIABLE, "").strip()
    return configured or "java"


def password() -> str:
    """The file password, from the ``MNYPW`` environment variable only.

    The password reaches the JVM through the environment (Model B) and is never
    a command-line argument. There is no
    ``.moneypw`` file fallback — the app's importer supplies it per request via
    the environment.
    """
    env = os.environ.get("MNYPW")
    if env:
        return env
    raise RuntimeError("MNYPW is not set; a password is required to decrypt a .mny")


def jar_paths() -> list[Path]:
    """Every pinned JAR's resolved location, in classpath order."""
    return [VENDOR / jar.file for jar in JARS]


def classpath() -> str:
    """The JVM classpath: compiled dumper classes + the pinned decoder JARs."""
    return os.pathsep.join([str(BUILD / "classes"), *map(str, jar_paths())])
