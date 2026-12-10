"""Checking a file before opening it, and one backend per file (story #0426)."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import system_subprocess_environment

from app import dbfile
from app.schema_version import head_revision

_BACKEND_DIR = Path(__file__).resolve().parents[1]


def _run(
    arguments: list[str], database: Path, **environment: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *arguments],
        cwd=_BACKEND_DIR,
        env={
            **system_subprocess_environment(),
            "MIDINERO_DATABASE_URL": f"sqlite+aiosqlite:///{database}",
            "MIDINERO_SETTINGS_FILE": os.environ["MIDINERO_SETTINGS_FILE"],
            **environment,
        },
        capture_output=True,
        text=True,
        check=False,
    )


def _migrated(database: Path, revision: str = "head") -> Path:
    if revision == "head":
        result = _run(["-m", "app.migrate"], database)
    else:
        result = _run(["-m", "alembic", "upgrade", revision], database)
    assert result.returncode == 0, result.stderr
    return database


def _snapshot(directory: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in directory.iterdir()}


# ---- the check --------------------------------------------------------------


def test_a_file_that_is_not_sqlite_is_refused_untouched(tmp_path: Path):
    target = tmp_path / "notes.test.db"
    target.write_text("not a database\n")
    before = _snapshot(tmp_path)
    verdict = dbfile.inspect(target)
    assert verdict == dbfile.Verdict(False, "not-midinero", dbfile.NOT_MIDINERO)
    assert _snapshot(tmp_path) == before


def test_a_sqlite_file_that_is_not_midinero_s_is_refused_untouched(tmp_path: Path):
    target = tmp_path / "other.test.db"
    connection = sqlite3.connect(target)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("CREATE TABLE things (id INTEGER PRIMARY KEY)")
    connection.commit()
    connection.close()
    before = _snapshot(tmp_path)
    assert dbfile.inspect(target).reason == "not-midinero"
    # No lock file, no -wal or -shm: the check wrote nothing at all.
    assert _snapshot(tmp_path) == before


def test_a_file_from_a_newer_build_is_refused_untouched(tmp_path: Path):
    target = _migrated(tmp_path / "newer.test.db")
    connection = sqlite3.connect(target)
    connection.execute("UPDATE alembic_version SET version_num = '9999_from_later'")
    connection.commit()
    connection.close()
    before = target.read_bytes()
    assert dbfile.inspect(target) == dbfile.Verdict(False, "newer", dbfile.NEWER)
    assert target.read_bytes() == before


def test_a_file_at_or_behind_head_may_be_opened(tmp_path: Path):
    at_head = _migrated(tmp_path / "head.test.db")
    behind = _migrated(tmp_path / "behind.test.db", "0026_import_fingerprint")
    for target in (at_head, behind):
        before = target.read_bytes()
        assert dbfile.inspect(target) == dbfile.Verdict(True)
        assert target.read_bytes() == before


def test_a_missing_file_is_refused(tmp_path: Path):
    assert dbfile.inspect(tmp_path / "gone.test.db").reason == "missing"


def test_a_locked_file_is_refused_until_its_lock_is_released(tmp_path: Path):
    target = _migrated(tmp_path / "busy.test.db")
    lock = dbfile.acquire(target)
    try:
        assert dbfile.inspect(target) == dbfile.Verdict(False, "in-use", dbfile.IN_USE)
        with pytest.raises(dbfile.DatabaseInUseError, match="another copy"):
            dbfile.acquire(target)
    finally:
        lock.release()
    assert dbfile.inspect(target).ok
    assert dbfile.lock_path(target).name == "busy.test.db.lock"


def test_the_cli_prints_one_json_verdict(tmp_path: Path, capsys):
    target = tmp_path / "plain.test.db"
    target.write_text("plain")
    assert dbfile.main(["check", str(target)]) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "not-midinero"
    assert dbfile.main(["check"]) == 2
    assert dbfile.main(["in-use", str(target)]) == 2


# ---- holding the lock for the shell (#0447) ---------------------------------


class _Stdin:
    """A stdin whose EOF arrives after *during* has looked at the lock."""

    def __init__(self, during: Callable[[], None]) -> None:
        self.buffer = self
        self._during = during

    def read(self) -> bytes:
        self._during()
        return b""


def test_hold_keeps_the_lock_until_stdin_closes(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
):
    target = tmp_path / "held.test.db"
    target.write_text("an old file")
    seen: list[bool] = []
    monkeypatch.setattr(
        sys, "stdin", _Stdin(lambda: seen.append(dbfile.in_use(target)))
    )
    assert dbfile.main(["hold", str(target)]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "ok": True,
        "reason": None,
        "message": None,
    }
    assert seen == [True]
    assert not dbfile.in_use(target)
    assert target.read_text() == "an old file"


def test_hold_refuses_at_once_when_another_backend_has_the_lock(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
):
    target = tmp_path / "busy.test.db"
    target.write_text("someone else's")
    monkeypatch.setattr(sys, "stdin", _Stdin(lambda: pytest.fail("must not wait")))
    lock = dbfile.acquire(target)
    try:
        assert dbfile.main(["hold", str(target)]) == 1
    finally:
        lock.release()
    assert json.loads(capsys.readouterr().out)["reason"] == "in-use"


def test_the_holder_process_has_the_lock_from_its_ok_until_eof(tmp_path: Path):
    target = tmp_path / "replaced.test.db"
    target.write_text("an old file")
    holder = subprocess.Popen(
        [sys.executable, "-m", "app.dbfile", "hold", str(target)],
        cwd=_BACKEND_DIR,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdin is not None and holder.stdout is not None
    try:
        assert json.loads(holder.stdout.readline())["ok"] is True
        assert dbfile.in_use(target)
    finally:
        holder.stdin.close()
        assert holder.wait(timeout=30) == 0
    assert not dbfile.in_use(target)


# ---- one backend per file ---------------------------------------------------


def test_migrate_refuses_a_database_another_backend_holds(tmp_path: Path):
    target = _migrated(tmp_path / "held.test.db", "0026_import_fingerprint")
    lock = dbfile.acquire(target)
    try:
        result = _run(["-m", "app.migrate"], target)
    finally:
        lock.release()
    assert result.returncode == 1
    assert dbfile.IN_USE in result.stderr
    connection = sqlite3.connect(target)
    try:
        stored = connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone()
    finally:
        connection.close()
    assert stored == ("0026_import_fingerprint",)


def test_migrate_releases_its_lock_when_it_is_done(tmp_path: Path):
    target = _migrated(tmp_path / "done.test.db")
    assert not dbfile.in_use(target)


_LIFESPAN = (
    "import asyncio\n"
    "from app.main import app, lifespan\n"
    "async def boot():\n"
    "    async with lifespan(app):\n"
    "        print('served')\n"
    "asyncio.run(boot())\n"
)


def test_a_server_will_not_start_on_a_database_another_backend_holds(tmp_path: Path):
    target = _migrated(tmp_path / "served.test.db")
    assert "served" in _run(["-c", _LIFESPAN], target).stdout
    lock = dbfile.acquire(target)
    try:
        refused = _run(["-c", _LIFESPAN], target)
    finally:
        lock.release()
    assert refused.returncode != 0
    assert "served" not in refused.stdout
    assert dbfile.IN_USE in refused.stderr


def test_a_failed_upgrade_leaves_the_file_at_its_old_revision(tmp_path: Path):
    """The upgrade runs on one connection and commits once (#0426)."""
    target = _migrated(tmp_path / "partial.test.db", "0026_import_fingerprint")
    connection = sqlite3.connect(target)
    # 0027 rebuilds application_settings and succeeds; 0028 drops chat_model,
    # which this view still names, so its rebuild fails after 0027 has run.
    connection.execute(
        "CREATE VIEW pin_chat_model AS SELECT chat_model FROM application_settings"
    )
    connection.commit()
    connection.close()

    result = _run(["-m", "app.migrate"], target)
    assert result.returncode == 1
    assert head_revision() not in result.stdout
    connection = sqlite3.connect(target)
    try:
        stored = connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone()
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(application_settings)")
        }
    finally:
        connection.close()
    assert stored == ("0026_import_fingerprint",)
    assert {"mask_amounts", "chat_model"} <= columns
