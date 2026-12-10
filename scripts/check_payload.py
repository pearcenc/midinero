#!/usr/bin/env python3
"""Prove the runtime payload runs without the machine it was built on (#0313).

`scripts/build_payload.py` assembles it; this runs it the way a copied bundle
will — **with a PATH that has no Python, no `uv`, no `java` and no `javac` on
it** — and checks the things whose absence is invisible until somebody
tries to use the app:

1. the payload computes the **same Alembic head** as this repository, from its
   own revision files (`alembic.ini` loads them by path, and
   `app/schema_version.py` refuses to serve otherwise — the classic bundler
   failure, and the one that looks nothing like a missing file);
2. it migrates a database and serves the API **and the built SPA** on a port;
3. the chat agent builds, which is where `pydantic-ai`'s, `uvicorn`'s and
   `fastapi`'s dynamic imports would be missing from a payload;
4. its SQLite has FTS5 with the porter tokenizer, which memory search needs
   (#0327);
5. it runs the server again from a **read-only** copy, because a `.app` is one.

Run it with `make payload-check`, which builds the payload first if it is not
there. It is not a pytest module because everything it asserts is about a
subprocess tree that must not import this repository's environment.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from build_payload import DEFAULT_OUTPUT, REPO_ROOT, Layout, child_environment
from disposable_db import require_disposable_file, require_disposable_settings

#: The suffix `scripts/disposable_db.py` requires of anything a check opens.
DISPOSABLE = ".test.db"
#: Its settings-file half (#0425). A payload is not a checkout, so without one
#: the backend would write the user's per-user settings file.
SETTINGS = ".test.json"


class CheckFailed(RuntimeError):
    """One of the properties above does not hold."""


def _payload_env(payload: Path, **extra: str) -> dict[str, str]:
    """The environment a payload process gets. Never the caller's."""
    layout = Layout(payload)
    environment = child_environment(layout, build_tools=False)
    if layout.platform == "win32":
        windows = Path(environment.get("SystemRoot", r"C:\Windows"))
        environment["PATH"] = str(windows / "System32")
    environment.update(extra)
    return environment


def _python(payload: Path) -> Path:
    return Layout(payload).python


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def check_head(payload: Path) -> str:
    """The payload's revision chain is the repository's, and it is present."""
    print("> the schema head the payload computes from its own revision files")
    theirs = subprocess.run(
        [
            str(_python(payload)),
            "-c",
            "from app.schema_version import head_revision; print(head_revision())",
        ],
        cwd=payload / "backend",
        env=_payload_env(payload),
        capture_output=True,
        check=False,
        text=True,
    )
    if theirs.returncode != 0:
        raise CheckFailed(
            f"the payload could not read its migrations:\n{theirs.stderr}"
        )
    ours = subprocess.run(
        [
            sys.executable,
            "-c",
            "from app.schema_version import head_revision; print(head_revision())",
        ],
        cwd=REPO_ROOT / "backend",
        check=True,
        capture_output=True,
        text=True,
    )
    if theirs.stdout.strip() != ours.stdout.strip():
        raise CheckFailed(
            f"payload head {theirs.stdout.strip()!r} != repository "
            f"{ours.stdout.strip()!r}"
        )
    manifest = json.loads((payload / "payload.json").read_text(encoding="utf-8"))
    if manifest["alembic_head"] != theirs.stdout.strip():
        raise CheckFailed("payload.json records a different head than the payload has")
    return theirs.stdout.strip()


def check_agent(payload: Path) -> None:
    """The chat agent builds, which is what the dynamic imports come down to.

    `pydantic-ai`, `uvicorn` and `fastapi` resolve parts of themselves at call
    time, and a payload missing one of those pieces imports cleanly and then
    fails on the first chat turn. Building the tool-free agent needs no key and
    no network, and touches the machinery that would be absent.
    """
    print("> the chat agent builds inside the payload")
    built = subprocess.run(
        [
            str(_python(payload)),
            "-c",
            "from app.agent import build_agent; build_agent()",
        ],
        cwd=payload / "backend",
        env=_payload_env(payload),
        capture_output=True,
        check=False,
        text=True,
    )
    if built.returncode != 0:
        raise CheckFailed(f"the chat agent could not be built:\n{built.stderr}")


#: What the baseline's ``memories_fts`` needs from the payload's SQLite (#0327).
FTS5_PROBE = (
    "import sqlite3; "
    "sqlite3.connect(':memory:').execute("
    "\"CREATE VIRTUAL TABLE t USING fts5(x, tokenize='porter unicode61')\"); "
    "print(sqlite3.sqlite_version)"
)


def check_fts5(payload: Path) -> str:
    """The payload's own SQLite can build the memory search index."""
    print("> the payload's SQLite has FTS5")
    probed = subprocess.run(
        [str(_python(payload)), "-I", "-c", FTS5_PROBE],
        env=_payload_env(payload),
        capture_output=True,
        check=False,
        text=True,
    )
    if probed.returncode != 0:
        raise CheckFailed(f"the payload's SQLite has no FTS5:\n{probed.stderr}")
    return probed.stdout.strip()


def check_serves(payload: Path, database: Path) -> None:
    """It migrates, serves the API, and serves the SPA it carries."""
    print(f"> migrating and serving from {payload}")
    url = f"sqlite+aiosqlite:///{require_disposable_file(database).as_posix()}"
    settings = str(
        require_disposable_settings(
            database.with_name(database.name.removesuffix(DISPOSABLE) + SETTINGS)
        )
    )
    environment = _payload_env(
        payload,
        MIDINERO_APP_DIR=str(database.parent),
        MIDINERO_DATABASE_URL=url,
        MIDINERO_SETTINGS_FILE=settings,
        MIDINERO_DISPOSABLE_ONLY="1",
    )
    migrated = subprocess.run(
        [str(_python(payload)), "-m", "app.migrate"],
        cwd=payload / "backend",
        env=environment,
        capture_output=True,
        check=False,
        text=True,
    )
    if migrated.returncode != 0:
        raise CheckFailed(f"migrations failed:\n{migrated.stderr}")
    if not database.is_file():
        raise CheckFailed(f"no database at {database}")

    port = _free_port()
    server = subprocess.Popen(
        [str(_python(payload)), "-m", "app.serve"],
        cwd=payload / "backend",
        env={
            **environment,
            "MIDINERO_HOST": "127.0.0.1",
            "MIDINERO_PORT": str(port),
            "MIDINERO_STATIC_DIR": str(payload / "frontend"),
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        _wait_for(f"http://127.0.0.1:{port}/health", server)
        for path, expected in (
            ("/api/accounts", "["),
            # The SPA: `app/spa.py` mounts it last, and a bundle that shipped no
            # `index.html` would serve a working API behind a blank window.
            ("/", "<!doctype html"),
        ):
            body = urllib.request.urlopen(
                f"http://127.0.0.1:{port}{path}", timeout=10
            ).read()
            text = body.decode("utf-8", "replace").lstrip().lower()
            if not text.startswith(expected.lower()):
                raise CheckFailed(f"{path} did not answer with {expected!r}")
    finally:
        server.terminate()
        server.wait(timeout=30)


def _wait_for(url: str, server: subprocess.Popen[str], seconds: int = 120) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise CheckFailed(f"the server exited:\n{server.stdout.read()}")
        try:
            urllib.request.urlopen(url, timeout=2).read()
            return
        except urllib.error.URLError, OSError:
            time.sleep(0.2)
    raise CheckFailed(f"{url} never answered")


def check_read_only(payload: Path, database: Path) -> None:
    """Serve from a copy whose payload files are read-only."""
    print("> the same, from a read-only copy")
    copy = database.parent / "read-only-payload"
    shutil.copytree(payload, copy, symlinks=True)
    if sys.platform == "win32":
        writable_files = []
        try:
            for path in copy.rglob("*"):
                if (
                    path.is_file()
                    and not path.is_symlink()
                    and path.stat().st_mode & stat.S_IWRITE
                ):
                    path.chmod(stat.S_IREAD)
                    writable_files.append(path)
            check_serves(copy, database)
        finally:
            for path in writable_files:
                path.chmod(stat.S_IREAD | stat.S_IWRITE)
    else:
        subprocess.run(["chmod", "-R", "a-w", str(copy)], check=True)
        try:
            check_serves(copy, database)
        finally:
            subprocess.run(["chmod", "-R", "u+w", str(copy)], check=True)


def check_sandbox(payload: Path) -> int:
    """The harness is present and every vendored file matches its digest (#0403)."""
    sandbox = payload / "sandbox"
    for name in ("page.mjs", "runner.mjs", "worker.mjs"):
        if not (sandbox / name).is_file():
            raise CheckFailed(f"the sandbox harness is missing {name}")
    vendored = sandbox / "vendor" / "pyodide"
    stamp = vendored / "VENDORED.json"
    if not stamp.is_file():
        raise CheckFailed("the sandbox has no verified Pyodide files")
    files = json.loads(stamp.read_text())["files"]
    for name, digest in files.items():
        data = (vendored / name).read_bytes() if (vendored / name).is_file() else b""
        if hashlib.sha256(data).hexdigest() != digest:
            raise CheckFailed(f"sandbox file {name} does not match its digest")
    return sum((vendored / name).stat().st_size for name in files)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", type=Path, default=DEFAULT_OUTPUT)
    arguments = parser.parse_args(argv)
    payload = arguments.payload.resolve()
    if not (payload / "payload.json").is_file():
        print(
            f"error: no payload at {payload}; run scripts/build_payload.py first",
            file=sys.stderr,
        )
        return 1

    workspace = Path(tempfile.mkdtemp(prefix="midinero-payload-"))
    try:
        head = check_head(payload)
        check_agent(payload)
        sqlite_version = check_fts5(payload)
        check_serves(payload, workspace / f"first{DISPOSABLE}")
        check_read_only(payload, workspace / f"second{DISPOSABLE}")
        sandbox_bytes = check_sandbox(payload)
    except (CheckFailed, OSError, subprocess.SubprocessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(workspace, ignore_errors=True)
    print(
        f"payload OK: schema head {head}, SQLite {sqlite_version} with FTS5, "
        "serves the API and the SPA, "
        "works read-only, "
        f"and carries {sandbox_bytes} verified bytes of Pyodide"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
