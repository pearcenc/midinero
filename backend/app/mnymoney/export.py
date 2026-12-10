"""Decrypt the .mny file and dump its tables to CSV.

This is the one step that needs a JVM. There is no pure-Python reader for
MSISAM; jackcess-encrypt is the only maintained implementation of the
decryption, so the Python side shells out to a small Java dumper vendored under
``app/mnymoney/java/``. Every path resolves inside the backend.

Password handling is unchanged and non-negotiable: the password reaches the JVM
only through the ``MNYPW`` environment variable, never argv, logs, or returns.
That is re-checked on the bundle's invocation path, which differs only in
*which* ``java`` is executed (``config.java_executable()``, #0313) — the
argument vector is the same one.

**The decoder is resolved before a request, not during one** (story #0213).
:func:`build` fetches the pinned JARs, verifies every one against the digests in
``decoder-jars.json``, and compiles the dumper; the container image runs it at
build time so the runtime image needs a JRE only, reaches no network, and writes
nothing. :func:`run` calls :func:`ensure` instead, which builds only what is
missing — so a fresh checkout still works on first import, and an image where
everything is already present does nothing at all.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

from app.mnymoney import config

# The desktop backend has no console, so Windows would open a visible one for
# Java; this package stays self-contained rather than import app.console (#0410).
_NO_WINDOW: dict[str, Any] = {}
if sys.platform == "win32":
    _NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW}

#: Read in chunks so an 8 MB JAR is not held twice in memory to be hashed.
_HASH_CHUNK = 1 << 20


class DecoderError(RuntimeError):
    """The decoder could not be prepared — a setup problem, not a bad password.

    Kept distinct from the dump failure below because they need different
    answers: a wrong password is the user's to fix from the Import page, and a
    missing or tampered JAR is the operator's.
    """


def _need(tool: str) -> None:
    if not _resolve(tool):
        sys.exit(f"{tool} not found on PATH -- a JDK is required to decrypt the .mny")


def _resolve(tool: str) -> str | None:
    """A tool named by path, or found on ``PATH``.

    A bundle's JRE is inside the bundle and therefore on nobody's ``PATH``
    (#0313), so ``MIDINERO_JAVA`` names it outright and this accepts a path as
    readily as a name.
    """
    if os.sep in tool:
        return tool if os.access(tool, os.X_OK) else None
    return shutil.which(tool)


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _verify(jar: config.Jar, dest: Path) -> None:
    """Refuse a JAR whose bytes are not the ones the lockfile pins.

    This code hands the user's file password to what these archives contain, so
    a mismatch is a hard failure with the file removed — never a warning, and
    never a "probably fine" that a later run would silently reuse.
    """
    actual = _digest(dest)
    if actual != jar.sha256:
        dest.unlink(missing_ok=True)
        raise DecoderError(
            f"{jar.file} does not match the digest pinned in "
            f"{config.LOCK.name}: expected {jar.sha256}, got {actual}. "
            "The file has been removed; it was not used."
        )


def fetch_jars(quiet: bool = False) -> None:
    """Download any missing pinned decoder JARs, and verify all of them."""
    config.VENDOR.mkdir(parents=True, exist_ok=True)
    for jar in config.JARS:
        dest = config.VENDOR / jar.file
        if not dest.exists():
            url = f"{config.MAVEN}/{jar.path}/{jar.file}"
            if not quiet:
                print(f"  fetching {jar.file}")
            tmp = dest.with_suffix(".part")
            try:
                urllib.request.urlretrieve(url, tmp)
                tmp.replace(dest)
            except Exception as exc:  # noqa: BLE001 - propagate a clear message
                tmp.unlink(missing_ok=True)
                raise DecoderError(f"could not download {url}: {exc}") from exc
        _verify(jar, dest)


def compile_java(quiet: bool = False) -> None:
    """Compile MnyDump.java unless a usable class is already present.

    The staleness check is skipped when ``javac`` is absent: the runtime image
    carries a JRE and a class compiled during the image build, and a source file
    whose mtime survived the copy must not turn that into a failed import.
    """
    src = config.JAVA_SRC / "MnyDump.java"
    out = config.BUILD / "classes"
    stamp = out / "MnyDump.class"
    if stamp.exists() and (
        stamp.stat().st_mtime >= src.stat().st_mtime or not shutil.which("javac")
    ):
        return
    _need("javac")
    out.mkdir(parents=True, exist_ok=True)
    if not quiet:
        print("  compiling MnyDump.java")
    cp = os.pathsep.join(str(path) for path in config.jar_paths())
    subprocess.run(
        ["javac", "-nowarn", "-cp", cp, "-d", str(out), str(src)], check=True
    )


def is_built() -> bool:
    """Whether the decoder is already present and needs neither net nor javac."""
    return (config.BUILD / "classes" / "MnyDump.class").exists() and all(
        path.exists() for path in config.jar_paths()
    )


def build(quiet: bool = False) -> None:
    """Resolve, verify and compile the decoder. Run at image build time."""
    fetch_jars(quiet)
    compile_java(quiet)


def ensure(quiet: bool = False) -> None:
    """Make the decoder usable, building only what a checkout is missing."""
    if is_built():
        return
    build(quiet)


def run(mny_path: Path | str, outdir: Path | str, quiet: bool = False) -> Path:
    """Dump a ``.mny`` to CSV tables under ``outdir`` and return that dir."""
    outdir = Path(outdir)
    ensure(quiet)
    java = config.java_executable()
    _need(java)
    env = dict(os.environ, MNYPW=config.password())
    if not quiet:
        print(f"reading {Path(mny_path).name}")
    proc = subprocess.run(
        [java, "-cp", config.classpath(), "MnyDump", str(mny_path), str(outdir)],
        env=env,
        capture_output=True,
        text=True,
        **_NO_WINDOW,
    )
    if proc.returncode != 0:
        # Never echo env; the password lives there.
        sys.exit(f"dump failed:\n{proc.stderr.strip()}")
    if not quiet:
        print(proc.stdout.rstrip())
    return outdir
