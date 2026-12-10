"""Verified copies of a database, and the automatic backups a feature asks for.

**One way to take a copy (#0454).** Every copy of a database goes through
:func:`copy_database`: File › Back Up…, the backup a restore puts in place,
and every automatic backup. It uses SQLite's online backup API in a single step
(``pages=-1``), so it reads one snapshot and never restarts under a concurrent
writer. It writes to a partial name in the destination's folder, owner-only
from creation, switches the copy to ``journal_mode=DELETE`` so it has no
sidecars, verifies it, and renames it into place. A copy that fails is deleted;
it is never left looking like a backup. Copying the file with the file system
is never used: committed data can still be in the ``-wal``.

The source gets :func:`app.dbfile.check_file`, not :func:`app.dbfile.inspect`:
the database being copied is normally open in its own backend.

``python -m app.backup <source> <destination> [--overwrite]`` runs the copy and
prints one JSON verdict line in the shape ``app.dbfile check`` uses. The
desktop shell calls it through the payload's interpreter.

**Automatic backups (#0457).** :func:`automatic_backup` takes a copy of the open
database before a risky change, into ``MIDINERO_BACKUP_DIR`` (the shell sets it
to ``<app dir>/backups``). Each database has its own subfolder, named by
:func:`subfolder_name`, and keeps the :data:`KEEP` newest automatic backups per
reason. No request ever supplies a destination: without the setting the answer
is *unavailable*.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final, Literal

from app import dbfile, sql_query
from app.config import settings

#: A database a test may copy; the same rule as `scripts/disposable_db.py`.
DISPOSABLE_SUFFIX: Final = ".test.db"
DATABASE_SUFFIX: Final = ".db"
#: SQLite's files beside a database. A copy is never written to one.
SIDECARS: Final = ("-wal", "-shm", "-journal", dbfile.LOCK_SUFFIX)
#: Automatic backups kept per reason per database.
KEEP: Final = 5
#: A reason is part of a file name, so it is a plain lowercase word.
REASON: Final = re.compile(r"^[a-z][a-z0-9-]*$")

SAME_FILE: Final = "A backup cannot be written over the database it copies."
EXISTS: Final = "A file with that name already exists."
NO_SPACE: Final = "There is not enough free space for the backup."
NO_FOLDER: Final = "The folder for the backup does not exist."
NOT_DISPOSABLE: Final = "Under test, only a *.test.db file may be copied."
FAILED: Final = "The backup could not be written."
UNAVAILABLE: Final = "Automatic backups are only available in the desktop app."


class BackupError(RuntimeError):
    """A copy that was refused or failed; nothing was left at the destination."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


# ---- names ------------------------------------------------------------------


def split_name(path: Path) -> tuple[str, str]:
    """A database's name without its suffix, and the suffix its backups get.

    A test database keeps ``.test.db``, so the name rule in
    `scripts/disposable_db.py` covers its backups too (#0452).
    """
    name = path.name
    if name.lower().endswith(DISPOSABLE_SUFFIX):
        return name[: -len(DISPOSABLE_SUFFIX)], DISPOSABLE_SUFFIX
    if name.lower().endswith(DATABASE_SUFFIX):
        return name[: -len(DATABASE_SUFFIX)], DATABASE_SUFFIX
    return name, DATABASE_SUFFIX


def partial_name(destination: Path, source: Path) -> str:
    """The name a copy is written under before it is verified.

    It ends in ``.db`` either way, so a checkout's ``*.db`` gitignore covers it.
    """
    stem, _ = split_name(destination)
    _, suffix = split_name(source)
    return f"{stem}.partial-{secrets.token_hex(4)}{suffix}"


def subfolder_name(database: Path) -> str:
    """The folder a database's automatic backups go in.

    The hash of the resolved path keeps two files with the same name in
    different folders apart; `desktop/src/files.js` computes the same name.
    """
    stem, _ = split_name(database)
    digest = hashlib.sha256(str(database.resolve()).encode("utf-8")).hexdigest()
    return f"{stem}-{digest[:12]}"


def automatic_name(database: Path, reason: str, when: datetime) -> str:
    """``<name> before <reason> YYYYMMDD-HHMMSS.db``."""
    if not REASON.match(reason):
        raise ValueError(f"not a backup reason: {reason!r}")
    stem, suffix = split_name(database)
    return f"{stem} before {reason} {when:%Y%m%d-%H%M%S}{suffix}"


def _automatic_pattern(database: Path, reason: str | None) -> re.Pattern[str]:
    stem, suffix = split_name(database)
    why = re.escape(reason) if reason else r"[a-z][a-z0-9-]*"
    return re.compile(
        rf"^{re.escape(stem)} before ({why}) (\d{{8}}-\d{{6}})(?:-(\d+))?"
        rf"{re.escape(suffix)}$"
    )


def unique_name(name: str, taken: Callable[[str], bool]) -> str:
    """*name*, or *name* with ``-2``, ``-3``… before its suffix if taken."""
    if not taken(name):
        return name
    stem, suffix = split_name(Path(name))
    counter = 2
    while taken(f"{stem}-{counter}{suffix}"):
        counter += 1
    return f"{stem}-{counter}{suffix}"


def _ordered(database: Path, reason: str | None, names: Iterable[str]) -> list[str]:
    """Automatic backups among *names*, newest first."""
    pattern = _automatic_pattern(database, reason)
    found: list[tuple[str, int, str]] = []
    for name in names:
        match = pattern.match(name)
        if match:
            found.append((match.group(2), int(match.group(3) or 1), name))
    return [name for *_, name in sorted(found, reverse=True)]


def to_prune(
    database: Path, reason: str, names: Iterable[str], keep: int = KEEP
) -> list[str]:
    """The automatic backups with *reason* beyond the *keep* newest.

    A name that is not an automatic backup of *database* with this reason, a
    manual backup among them, is never returned.
    """
    return _ordered(database, reason, names)[keep:]


def newest(database: Path, names: Iterable[str]) -> str | None:
    """The newest automatic backup of *database* among *names*, any reason."""
    ordered = _ordered(database, None, names)
    return ordered[0] if ordered else None


# ---- the copy -----------------------------------------------------------------


def _files(path: Path) -> list[Path]:
    return [path, *(path.with_name(path.name + suffix) for suffix in SIDECARS)]


def _same(a: Path, b: Path) -> bool:
    if a.resolve() == b.resolve():
        return True
    try:
        return a.exists() and b.exists() and a.samefile(b)
    except OSError:
        return False


def _remove(path: Path) -> None:
    for part in _files(path)[:-1]:
        part.unlink(missing_ok=True)


def _create_private(path: Path) -> None:
    """Create *path* empty and owner-only, failing if it exists."""
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(descriptor)


def _verify(copy: sqlite3.Connection, revision: str) -> str | None:
    """Why the copy is not a good backup, or ``None``."""
    integrity = copy.execute("PRAGMA integrity_check").fetchall()
    if integrity != [("ok",)]:
        return "The copy failed SQLite's integrity check."
    if copy.execute("PRAGMA foreign_key_check").fetchall():
        return "The copy failed SQLite's foreign-key check."
    row = copy.execute("SELECT version_num FROM alembic_version").fetchone()
    if row is None or str(row[0]) != revision:
        return "The copy is not at the same schema version as the database."
    return None


def _place(partial: Path, destination: Path, *, overwrite: bool) -> None:
    """Rename the verified copy into place, refusing an existing file unless
    *overwrite*."""
    if overwrite:
        os.replace(partial, destination)
    elif os.name == "nt":  # pragma: no cover - exercised on Windows
        os.rename(partial, destination)  # never replaces on Windows
    else:
        os.link(partial, destination)  # fails if it exists, atomically
        partial.unlink()


def copy_database(source: Path, destination: Path, *, overwrite: bool = False) -> None:
    """Copy *source* to *destination* through the online backup API, verified.

    Raises :class:`BackupError` with a reason; nothing is then left at the
    destination or under a partial name.
    """
    source = source.absolute()
    destination = destination.absolute()
    if any(_same(destination, part) for part in _files(source)):
        raise BackupError("same-file", SAME_FILE)
    if settings.disposable_only and not all(
        path.name.endswith(DISPOSABLE_SUFFIX) for path in (source, destination)
    ):
        raise BackupError("not-disposable", NOT_DISPOSABLE)
    created = _missing_sidecars(source)
    try:
        _checked_copy(source, destination, overwrite=overwrite)
    finally:
        _tidy(source, created)


def _checked_copy(source: Path, destination: Path, *, overwrite: bool) -> None:
    verdict = dbfile.check_file(source, live=True)
    if not verdict.ok:
        raise BackupError(verdict.reason or "failed", verdict.message or FAILED)
    revision = dbfile.stored_revision(source, live=True)
    if revision is None:  # pragma: no cover - check_file has just read it
        raise BackupError("not-midinero", dbfile.NOT_MIDINERO)
    if destination.exists() and not overwrite:
        raise BackupError("exists", EXISTS)
    folder = destination.parent
    if not folder.is_dir():
        raise BackupError("no-folder", NO_FOLDER)
    if shutil.disk_usage(folder).free < source.stat().st_size:
        raise BackupError("space", NO_SPACE)

    partial = folder / partial_name(destination, source)
    try:
        _create_private(partial)
        _copy(source, partial, revision)
        _place(partial, destination, overwrite=overwrite)
    except (OSError, sqlite3.Error) as exc:
        if isinstance(exc, FileExistsError):
            raise BackupError("exists", EXISTS) from exc
        raise BackupError("failed", f"{FAILED} {exc}") from exc
    finally:
        _remove(partial)


def _copy(source: Path, partial: Path, revision: str) -> None:
    reader = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
    try:
        writer = sqlite3.connect(partial)
        try:
            # One step: one snapshot, which a concurrent writer cannot restart.
            reader.backup(writer, pages=-1)
            writer.execute("PRAGMA journal_mode=DELETE")
            problem = _verify(writer, revision)
        finally:
            writer.close()
    finally:
        reader.close()
    if problem:
        raise BackupError("failed", problem)


def _missing_sidecars(source: Path) -> list[Path]:
    return [
        side
        for side in (source.with_name(source.name + end) for end in ("-wal", "-shm"))
        if not side.exists()
    ]


def _tidy(source: Path, created: list[Path]) -> None:
    """Remove the empty ``-wal`` and ``-shm`` that reading a WAL-mode file
    read-only leaves beside it, so a source nothing has open is unchanged.

    Never while a backend holds the source's lock: it may be using them.
    """
    if not created or dbfile.in_use(source):
        return
    wal = source.with_name(source.name + "-wal")
    if wal.exists() and wal.stat().st_size > 0:
        return
    for side in created:
        side.unlink(missing_ok=True)


# ---- automatic backups -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AutomaticBackup:
    """What a feature is told after asking for a backup."""

    status: Literal["ok", "unavailable", "failed"]
    path: Path | None = None
    message: str | None = None

    @property
    def name(self) -> str | None:
        return self.path.name if self.path else None


def backup_root() -> Path | None:
    """The automatic backups folder this run was given, if any."""
    configured = settings.backup_dir.strip()
    return Path(configured).expanduser() if configured else None


def database_folder(database: Path, root: Path) -> Path:
    return root / subfolder_name(database)


def automatic_backup(
    reason: str,
    *,
    database: Path | None = None,
    now: Callable[[], datetime] = datetime.now,
) -> AutomaticBackup:
    """Back up *database* (the configured one by default) before a change.

    Then prune that database's automatic backups with this *reason* to the
    :data:`KEEP` newest, skipping any file whose lock is held.
    """
    root = backup_root()
    source = database or sql_query.database_path(settings)
    if root is None or source is None:
        return AutomaticBackup("unavailable", message=UNAVAILABLE)
    folder = database_folder(source, root)
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        name = unique_name(
            automatic_name(source, reason, now()),
            lambda candidate: (folder / candidate).exists(),
        )
        target = folder / name
        copy_database(source, target)
    except BackupError as exc:
        return AutomaticBackup("failed", message=exc.message)
    except OSError as exc:
        return AutomaticBackup("failed", message=f"{FAILED} {exc}")
    for old in to_prune(source, reason, (p.name for p in folder.iterdir())):
        candidate = folder / old
        if dbfile.in_use(candidate):
            continue
        candidate.unlink(missing_ok=True)
        dbfile.lock_path(candidate).unlink(missing_ok=True)
    return AutomaticBackup("ok", path=target)


async def take_automatic_backup(reason: str) -> AutomaticBackup:
    """:func:`automatic_backup`, off the event loop."""
    return await asyncio.to_thread(automatic_backup, reason)


def latest_automatic(database: Path | None = None) -> str | None:
    """The name of the open database's newest automatic backup, if any."""
    root = backup_root()
    source = database or sql_query.database_path(settings)
    if root is None or source is None:
        return None
    folder = database_folder(source, root)
    if not folder.is_dir():
        return None
    return newest(source, (p.name for p in folder.iterdir()))


# ---- the command line -------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    overwrite = "--overwrite" in arguments
    paths = [argument for argument in arguments if argument != "--overwrite"]
    if len(paths) != 2 or len(arguments) - len(paths) > 1:
        print(
            "usage: python -m app.backup <source> <destination> [--overwrite]",
            file=sys.stderr,
        )
        return 2
    source, destination = (Path(path).expanduser() for path in paths)
    previous = os.umask(0o077) if os.name != "nt" else None
    try:
        copy_database(source, destination, overwrite=overwrite)
    except BackupError as exc:
        verdict: dict[str, object] = {
            "ok": False,
            "reason": exc.reason,
            "message": exc.message,
        }
    else:
        verdict = {"ok": True, "reason": None, "message": None}
    finally:
        if previous is not None:
            os.umask(previous)
    print(json.dumps(verdict), flush=True)
    return 0 if verdict["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
