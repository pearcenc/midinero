"""Verified copies and automatic backups (#0452, #0454, #0457, #0458)."""

from __future__ import annotations

import atexit
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from conftest import system_subprocess_environment
from disposable_db import (
    NotDisposableError,
    is_disposable_file,
    require_disposable_file,
)

from app import backup, dbfile
from app.config import settings
from app.main import app as fastapi_app
from app.schema_version import head_revision

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_WHEN = datetime(2026, 11, 23, 14, 5, 9)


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
            "MIDINERO_DISPOSABLE_ONLY": "1",
            **environment,
        },
        capture_output=True,
        text=True,
        check=False,
    )


_TEMPLATES = Path(tempfile.mkdtemp(prefix="midinero-backup-templates-"))
atexit.register(lambda: shutil.rmtree(_TEMPLATES, ignore_errors=True))


def _migrated(database: Path, revision: str = "head") -> Path:
    """A copy of a database migrated once per revision for this module.

    A migration is a subprocess that takes seconds on a CI runner, so each
    revision is migrated once and copied; the template is closed, so it has no
    `-wal` to lose.
    """
    template = _TEMPLATES / f"{revision}.test.db"
    if not template.exists():
        if revision == "head":
            result = _run(["-m", "app.migrate"], template)
        else:
            result = _run(["-m", "alembic", "upgrade", revision], template)
        assert result.returncode == 0, result.stderr
        assert not Path(f"{template}-wal").exists()
    shutil.copyfile(template, database)
    return database


def _wal(database: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(database, check_same_thread=False)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA foreign_keys=ON")
    return connection


def _add_entries(connection: sqlite3.Connection, count: int, day: str) -> None:
    account = connection.execute("SELECT id FROM accounts LIMIT 1").fetchone()
    if account is None:
        connection.execute(
            "INSERT INTO accounts (name, kind) VALUES ('Synthetic', 'checking')"
        )
        account = connection.execute("SELECT id FROM accounts LIMIT 1").fetchone()
    connection.executemany(
        "INSERT INTO ledger_entries (account_id, date, amount, payee, source) "
        "VALUES (?, ?, -100, 'Synthetic payee', 'manual')",
        [(account[0], day)] * count,
    )
    connection.commit()


def _count(database: Path) -> int:
    connection = sqlite3.connect(database)
    try:
        return int(
            connection.execute("SELECT count(*) FROM ledger_entries").fetchone()[0]
        )
    finally:
        connection.close()


@pytest.fixture
def source(tmp_path: Path) -> Path:
    return _migrated(tmp_path / "books.test.db")


@pytest.fixture
def backup_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "backups"
    monkeypatch.setattr(settings, "backup_dir", str(root))
    return root


@pytest.fixture(autouse=True)
def _disposable_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "disposable_only", True)


# ---- names --------------------------------------------------------------------


def test_a_test_database_s_backups_keep_the_test_suffix() -> None:
    assert backup.split_name(Path("/b/books.test.db")) == ("books", ".test.db")
    assert backup.split_name(Path("/b/Household.db")) == ("Household", ".db")
    assert backup.split_name(Path("/b/plain")) == ("plain", ".db")
    assert (
        backup.automatic_name(Path("/b/books.test.db"), "upgrade", _WHEN)
        == "books before upgrade 20261123-140509.test.db"
    )
    assert (
        backup.automatic_name(Path("/b/Household.db"), "money-import", _WHEN)
        == "Household before money-import 20261123-140509.db"
    )
    partial = backup.partial_name(Path("/b/copy.test.db"), Path("/b/books.test.db"))
    assert partial.startswith("copy.partial-") and partial.endswith(".test.db")
    plain = backup.partial_name(Path("/b/copy.db"), Path("/b/Household.db"))
    assert plain.endswith(".db") and not plain.endswith(".test.db")
    with pytest.raises(ValueError):
        backup.automatic_name(Path("/b/x.db"), "../escape", _WHEN)


def test_two_databases_with_one_name_get_separate_subfolders(tmp_path: Path) -> None:
    first = backup.subfolder_name(tmp_path / "a" / "books.test.db")
    second = backup.subfolder_name(tmp_path / "b" / "books.test.db")
    assert first != second
    assert first.startswith("books-") and len(first) == len("books-") + 12


def test_a_taken_name_gets_a_counter() -> None:
    taken = {"x before upgrade 1.db", "x before upgrade 1-2.db"}
    assert backup.unique_name("x before upgrade 1.db", taken.__contains__) == (
        "x before upgrade 1-3.db"
    )
    assert backup.unique_name("free.db", taken.__contains__) == "free.db"


def test_retention_keeps_the_five_newest_per_reason_and_nothing_else() -> None:
    database = Path("/b/books.test.db")
    upgrades = [f"books before upgrade 2026010{n}-000000.test.db" for n in range(1, 8)]
    names = [
        *upgrades,
        "books before upgrade 20260107-000000-2.test.db",
        "books before money-import 20260101-000000.test.db",
        "books backup 2026-01-01 0000.test.db",
        "other before upgrade 20260101-000000.test.db",
    ]
    pruned = backup.to_prune(database, "upgrade", names)
    assert sorted(pruned) == sorted(upgrades[:3])
    assert backup.to_prune(database, "money-import", names) == []
    assert backup.newest(database, names) == (
        "books before upgrade 20260107-000000-2.test.db"
    )
    assert backup.newest(database, ["unrelated.db"]) is None


# ---- the copy -----------------------------------------------------------------


def test_a_copy_is_verified_private_and_leaves_no_sidecars(
    source: Path, tmp_path: Path
) -> None:
    connection = _wal(source)
    _add_entries(connection, 3, "2026-11-01")
    destination = tmp_path / "out" / "copy.test.db"
    destination.parent.mkdir()
    try:
        # The rows are still in the -wal: a file-system copy would lose them.
        assert Path(f"{source}-wal").exists()
        backup.copy_database(source, destination)
    finally:
        connection.close()
    assert _count(destination) == 3
    assert sorted(p.name for p in destination.parent.iterdir()) == ["copy.test.db"]
    if os.name != "nt":
        assert destination.stat().st_mode & 0o777 == 0o600
    copy = sqlite3.connect(destination)
    try:
        assert copy.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        assert copy.execute("SELECT version_num FROM alembic_version").fetchone() == (
            head_revision(),
        )
    finally:
        copy.close()


def test_a_copy_taken_during_writes_holds_everything_committed_before_it(
    source: Path, tmp_path: Path
) -> None:
    writer = _wal(source)
    _add_entries(writer, 200, "2026-10-01")
    committed_before = _count(source)
    stop = threading.Event()

    def keep_writing() -> None:
        while not stop.is_set():
            _add_entries(writer, 20, "2026-10-02")

    thread = threading.Thread(target=keep_writing)
    thread.start()
    try:
        destination = tmp_path / "during.test.db"
        backup.copy_database(source, destination)
    finally:
        stop.set()
        thread.join()
        writer.close()
    copied = _count(destination)
    assert copied >= committed_before
    assert copied % 20 == 0  # whole transactions only
    copy = sqlite3.connect(destination)
    try:
        assert copy.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    finally:
        copy.close()


def test_a_source_its_backend_holds_is_still_copied(source: Path, tmp_path: Path):
    lock = dbfile.acquire(source)
    try:
        assert dbfile.inspect(source).reason == "in-use"
        assert dbfile.check_file(source, live=True).ok
        backup.copy_database(source, tmp_path / "held-copy.test.db")
    finally:
        lock.release()
    assert (tmp_path / "held-copy.test.db").is_file()


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal", ".lock"])
def test_the_source_and_its_sidecars_are_refused_as_destinations(
    source: Path, suffix: str
) -> None:
    before = source.read_bytes()
    with pytest.raises(backup.BackupError) as refused:
        backup.copy_database(source, Path(f"{source}{suffix}"), overwrite=True)
    assert refused.value.reason == "same-file"
    assert source.read_bytes() == before


def test_an_existing_file_is_overwritten_only_when_asked(
    source: Path, tmp_path: Path
) -> None:
    destination = tmp_path / "there.test.db"
    destination.write_text("already here")
    with pytest.raises(backup.BackupError) as refused:
        backup.copy_database(source, destination)
    assert refused.value.reason == "exists"
    assert destination.read_text() == "already here"
    backup.copy_database(source, destination, overwrite=True)
    assert dbfile.check_file(destination).ok


@pytest.mark.parametrize(
    ("content", "reason"), [(None, "missing"), ("text", "not-midinero")]
)
def test_a_source_that_fails_the_file_check_is_refused(
    tmp_path: Path, content: str | None, reason: str
) -> None:
    bad = tmp_path / "bad.test.db"
    if content is not None:
        bad.write_text(content)
    with pytest.raises(backup.BackupError) as refused:
        backup.copy_database(bad, tmp_path / "out.test.db")
    assert refused.value.reason == reason
    assert not (tmp_path / "out.test.db").exists()


def test_a_newer_source_is_refused(source: Path, tmp_path: Path) -> None:
    connection = sqlite3.connect(source)
    connection.execute("UPDATE alembic_version SET version_num = '9999_later'")
    connection.commit()
    connection.close()
    with pytest.raises(backup.BackupError, match="newer version"):
        backup.copy_database(source, tmp_path / "out.test.db")


def test_a_full_disk_or_a_missing_folder_is_refused(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(backup.BackupError) as missing:
        backup.copy_database(source, tmp_path / "nowhere" / "out.test.db")
    assert missing.value.reason == "no-folder"
    monkeypatch.setattr(
        backup.shutil,
        "disk_usage",
        lambda _path: backup.shutil._ntuple_diskusage(1, 1, 0),
    )
    with pytest.raises(backup.BackupError) as full:
        backup.copy_database(source, tmp_path / "out.test.db")
    assert full.value.reason == "space"


def test_a_copy_that_fails_verification_leaves_nothing(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup, "_verify", lambda _copy, _revision: "broken on purpose")
    with pytest.raises(backup.BackupError, match="broken on purpose"):
        backup.copy_database(source, tmp_path / "out.test.db")
    assert sorted(p.name for p in tmp_path.iterdir() if "out" in p.name) == []
    assert not [p for p in tmp_path.iterdir() if ".partial-" in p.name]


def test_a_copy_that_fails_while_writing_leaves_nothing(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*_args: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(backup, "_copy", explode)
    with pytest.raises(backup.BackupError) as failed:
        backup.copy_database(source, tmp_path / "out.test.db")
    assert failed.value.reason == "failed"
    assert not [p for p in tmp_path.iterdir() if ".partial-" in p.name]


def test_the_verification_names_each_problem(source: Path) -> None:
    connection = sqlite3.connect(source)
    try:
        assert backup._verify(connection, head_revision()) is None
        assert "schema version" in str(backup._verify(connection, "0001_other"))
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute(
            "INSERT INTO ledger_entries (account_id, date, amount, payee, source) "
            "VALUES (999, '2026-01-01', 1, 'Orphan', 'manual')"
        )
        assert "foreign-key" in str(backup._verify(connection, head_revision()))
    finally:
        connection.close()


def test_under_test_only_disposable_files_are_copied(
    source: Path, tmp_path: Path
) -> None:
    with pytest.raises(backup.BackupError) as refused:
        backup.copy_database(source, tmp_path / "midinero.db")
    assert refused.value.reason == "not-disposable"
    assert is_disposable_file(tmp_path / "x.test.db")
    assert not is_disposable_file(tmp_path / "midinero.db")
    with pytest.raises(NotDisposableError):
        require_disposable_file(tmp_path / "midinero.db")
    assert backup.DISPOSABLE_SUFFIX == ".test.db"


def test_the_cli_prints_one_verdict_line(source: Path, tmp_path: Path) -> None:
    destination = tmp_path / "cli.test.db"
    done = _run(["-m", "app.backup", str(source), str(destination)], source)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.strip().splitlines()[-1]) == {
        "ok": True,
        "reason": None,
        "message": None,
    }
    again = _run(["-m", "app.backup", str(source), str(destination)], source)
    assert again.returncode == 1
    assert json.loads(again.stdout)["reason"] == "exists"
    forced = _run(
        ["-m", "app.backup", str(source), str(destination), "--overwrite"], source
    )
    assert forced.returncode == 0
    assert backup.main(["only-one"]) == 2


# ---- automatic backups -----------------------------------------------------------


def test_without_a_folder_automatic_backups_are_unavailable(source: Path) -> None:
    assert settings.backup_dir == ""
    result = backup.automatic_backup("upgrade", database=source)
    assert result.status == "unavailable"
    assert result.name is None
    assert backup.latest_automatic(source) is None


def test_an_automatic_backup_is_named_and_pruned(
    source: Path, backup_dir: Path
) -> None:
    folder = backup_dir / backup.subfolder_name(source)
    clock = iter(datetime(2026, 1, day, 9, 0, 0) for day in range(1, 20))
    names = [
        backup.automatic_backup("upgrade", database=source, now=lambda: next(clock))
    ]
    manual = folder / "books backup 2020-01-01 0000.test.db"
    manual.write_text("a manual backup")
    names += [
        backup.automatic_backup("upgrade", database=source, now=lambda: next(clock))
        for _ in range(6)
    ]
    assert all(result.status == "ok" for result in names)
    assert names[-1].name == "books before upgrade 20260107-090000.test.db"
    kept = sorted(p.name for p in folder.iterdir() if " before upgrade " in p.name)
    assert kept == sorted(str(result.name) for result in names[2:])
    assert manual.read_text() == "a manual backup"
    assert backup.latest_automatic(source) == names[-1].name
    if os.name != "nt":
        assert folder.stat().st_mode & 0o777 == 0o700


def test_a_locked_backup_is_never_pruned(source: Path, backup_dir: Path) -> None:
    clock = iter(datetime(2026, 2, day, 9, 0, 0) for day in range(1, 20))
    first = backup.automatic_backup("upgrade", database=source, now=lambda: next(clock))
    assert first.path is not None
    lock = dbfile.acquire(first.path)
    try:
        for _ in range(backup.KEEP + 1):
            backup.automatic_backup("upgrade", database=source, now=lambda: next(clock))
    finally:
        lock.release()
    assert first.path.exists()


def test_a_same_second_backup_gets_a_counter(source: Path, backup_dir: Path) -> None:
    one = backup.automatic_backup("upgrade", database=source, now=lambda: _WHEN)
    two = backup.automatic_backup("upgrade", database=source, now=lambda: _WHEN)
    assert one.name == "books before upgrade 20261123-140509.test.db"
    assert two.name == "books before upgrade 20261123-140509-2.test.db"


def test_a_failed_automatic_backup_says_why(source: Path, backup_dir: Path) -> None:
    backup_dir.write_text("a file where the folder should be")
    result = backup.automatic_backup("upgrade", database=source)
    assert result.status == "failed"
    assert result.message


@pytest.fixture
async def client() -> Iterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_the_spa_learns_availability_and_the_newest_backup(
    client: httpx.AsyncClient, backup_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_database = backup.sql_query.database_path(settings)
    assert open_database is not None
    response = await client.get("/api/backups")
    assert response.json() == {"available": True, "latest": None}
    taken = await backup.take_automatic_backup("money-import")
    assert taken.status == "ok"
    response = await client.get("/api/backups")
    assert response.json() == {"available": True, "latest": taken.name}
    monkeypatch.setattr(settings, "backup_dir", "")
    response = await client.get("/api/backups")
    assert response.json() == {"available": False, "latest": None}


# ---- before a schema upgrade (#0458) ----------------------------------------------


def test_a_file_behind_head_is_backed_up_before_it_is_migrated(tmp_path: Path):
    target = _migrated(tmp_path / "old.test.db", "0026_import_fingerprint")
    root = tmp_path / "auto"
    done = _run(["-m", "app.migrate"], target, MIDINERO_BACKUP_DIR=str(root))
    assert done.returncode == 0, done.stderr
    folder = root / backup.subfolder_name(target)
    (copy,) = folder.iterdir()
    assert copy.name.startswith("old before upgrade ")
    assert dbfile.stored_revision(copy) == "0026_import_fingerprint"
    assert dbfile.stored_revision(target) == head_revision()

    # At head already: no second backup.
    again = _run(["-m", "app.migrate"], target, MIDINERO_BACKUP_DIR=str(root))
    assert again.returncode == 0
    assert len(list(folder.iterdir())) == 1


def test_the_upgrade_backup_can_be_turned_off_and_is_skipped_without_a_folder(
    tmp_path: Path,
) -> None:
    root = tmp_path / "auto"
    off = _migrated(tmp_path / "off.test.db", "0026_import_fingerprint")
    done = _run(
        ["-m", "app.migrate"],
        off,
        MIDINERO_BACKUP_DIR=str(root),
        MIDINERO_UPGRADE_BACKUP="0",
    )
    assert done.returncode == 0, done.stderr
    assert not root.exists()
    bare = _migrated(tmp_path / "bare.test.db", "0026_import_fingerprint")
    done = _run(["-m", "app.migrate"], bare)
    assert done.returncode == 0
    assert "without a backup" in done.stderr
    # A new file takes no backup either.
    fresh = tmp_path / "fresh.test.db"
    assert (
        _run(["-m", "app.migrate"], fresh, MIDINERO_BACKUP_DIR=str(root)).returncode
        == 0
    )
    assert not root.exists()


def test_a_failed_upgrade_backup_stops_the_migration(tmp_path: Path) -> None:
    target = _migrated(tmp_path / "stuck.test.db", "0026_import_fingerprint")
    blocker = tmp_path / "auto"
    blocker.write_text("not a folder")
    done = _run(["-m", "app.migrate"], target, MIDINERO_BACKUP_DIR=str(blocker))
    assert done.returncode == 1
    assert "backup before upgrading failed" in done.stderr
    assert dbfile.stored_revision(target) == "0026_import_fingerprint"


# ---- the check's summary (#0456) ---------------------------------------------------


def test_check_describes_an_ok_file_without_changing_it(
    source: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    connection = sqlite3.connect(source)
    _add_entries(connection, 2, "2026-03-04")
    _add_entries(connection, 1, "2026-05-06")
    connection.close()
    before = source.read_bytes()
    assert dbfile.main(["check", str(source)]) == 0
    line = json.loads(capsys.readouterr().out)
    assert line["ok"] is True
    assert line["transactions"] == 3
    assert line["newest_transaction"] == "2026-05-06"
    assert source.read_bytes() == before


def test_a_live_read_sees_a_revision_still_in_the_wal(source: Path) -> None:
    connection = _wal(source)
    connection.execute("PRAGMA wal_autocheckpoint=0")
    connection.execute(
        "UPDATE alembic_version SET version_num = '0026_import_fingerprint'"
    )
    connection.commit()
    try:
        assert dbfile.stored_revision(source, live=True) == "0026_import_fingerprint"
    finally:
        connection.close()


def test_copying_a_wal_file_nothing_has_open_leaves_no_sidecars(
    source: Path, tmp_path: Path
) -> None:
    assert not Path(f"{source}-wal").exists()
    before = source.read_bytes()
    backup.copy_database(source, tmp_path / "quiet.test.db")
    assert source.read_bytes() == before
    assert not Path(f"{source}-wal").exists()
    assert not Path(f"{source}-shm").exists()
