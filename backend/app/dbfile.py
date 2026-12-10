"""Checking a database file before touching it, and locking the one in use (#0426).

The desktop app can open any file the user picks, and ``app.migrate`` runs
``alembic upgrade head`` on whatever it is given: a SQLite file with no
``alembic_version`` table would get midinero's whole schema written into it.
So the shell asks first, with :func:`inspect`, which reads the file without
changing a byte of it, and refuses when it is

* not SQLite, or SQLite with no ``alembic_version`` table — not midinero's;
* at a revision this build's migration history does not contain — written by a
  newer build, and nothing ever downgrades or rebuilds a file;
* locked by another backend.

**The lock.** In WAL mode with a busy timeout SQLite lets a second process open
the same file, so "open somewhere else" needs its own mechanism. Every backend
takes an exclusive OS lock on ``<file>.lock`` beside the database:
``app.migrate`` for its run, and the app's lifespan from startup until exit,
whatever launched it (``app.serve``, ``make dev``'s uvicorn, an evaluation).
Both wait a few seconds for a lock that is being released — a backend told to
stop holds it until its pool is closed — before refusing.
The OS releases the lock when the process dies (``fcntl.flock``, or
``msvcrt.locking`` on Windows), so a crash leaves nothing stale. The lock file
itself is left in place: deleting a lock file another process may be about to
lock would break the exclusion it exists for.

**The file check and the lock check are separate (#0454).** :func:`check_file`
answers the first two questions and :func:`inspect` adds the third. A backup
(:mod:`app.backup`) runs the file check only, because the database it copies is
normally open in its own backend; it reads the revision over an ordinary
read-only connection, which sees the WAL. ``immutable=1`` is only for a file
nothing has open.

``python -m app.dbfile check <path>`` prints one JSON line the shell reads, and
exits 0 when the answer is "go ahead". An ``ok`` line also carries the file's
transaction count and newest transaction date, which Restore from Backup…
shows before it asks (#0456). ``python -m app.dbfile hold <path>`` takes
the lock for the shell, which cannot lock a file itself: it prints the same
line, then holds the lock until its stdin closes. File › New's Replace moves the
old file aside only while a holder has said yes, so no backend can open it in
between (#0447).
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import IO, Final

from alembic.config import Config
from alembic.script import ScriptDirectory

from app.schema_version import ALEMBIC_INI

SQLITE_HEADER: Final = b"SQLite format 3\x00"
LOCK_SUFFIX: Final = ".lock"
#: How long a backend starting up waits for a lock being released: the one a
#: backend that was just told to stop holds until its pool is closed.
LOCK_WAIT_SECONDS: Final = 10.0

NOT_MIDINERO: Final = "This file is not a midinero database."
NEWER: Final = "This file was made by a newer version of midinero."
IN_USE: Final = "This file is open in another copy of midinero."
MISSING: Final = "This file does not exist."


class DatabaseInUseError(RuntimeError):
    """Another backend holds this database's lock."""


@dataclass(frozen=True, slots=True)
class Verdict:
    ok: bool
    reason: str | None = None
    message: str | None = None


def lock_path(database: Path) -> Path:
    return database.with_name(database.name + LOCK_SUFFIX)


class DatabaseLock:
    """An exclusive lock on one database, held until :meth:`release` or exit."""

    def __init__(self, database: Path, handle: IO[bytes]) -> None:
        self.database = database
        self._handle: IO[bytes] | None = handle

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            _unlock(handle)
        finally:
            handle.close()


def _lock(handle: IO[bytes]) -> None:
    if os.name == "nt":  # pragma: no cover - exercised on Windows
        import msvcrt  # noqa: PLC0415

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
    else:
        import fcntl  # noqa: PLC0415

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(handle: IO[bytes]) -> None:
    if os.name == "nt":  # pragma: no cover - exercised on Windows
        import msvcrt  # noqa: PLC0415

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
    else:
        import fcntl  # noqa: PLC0415

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def acquire(database: Path, *, wait: float = 0.0) -> DatabaseLock:
    """Lock *database*, waiting up to *wait* seconds, or raise
    :class:`DatabaseInUseError`."""
    path = lock_path(database)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    handle = os.fdopen(descriptor, "r+b")
    deadline = time.monotonic() + wait
    while True:
        try:
            _lock(handle)
        except OSError as exc:
            if time.monotonic() < deadline:
                time.sleep(0.1)
                continue
            handle.close()
            raise DatabaseInUseError(f"{database}: {IN_USE}") from exc
        return DatabaseLock(database, handle)


def in_use(database: Path) -> bool:
    """Whether another backend holds *database*'s lock right now."""
    try:
        acquire(database).release()
    except DatabaseInUseError:
        return True
    return False


def _known_revisions() -> set[str]:
    script = ScriptDirectory.from_config(Config(str(ALEMBIC_INI)))
    return {revision.revision for revision in script.walk_revisions()}


def _read_only(database: Path, *, live: bool) -> sqlite3.Connection:
    """A connection that cannot write *database*.

    ``immutable=1`` tells SQLite nothing else can change the file, so it takes
    no locks and creates no ``-wal``/``-shm`` files. It also ignores the WAL,
    so a file another process has open (*live*) is read with ``mode=ro`` only.
    """
    query = "mode=ro" if live else "mode=ro&immutable=1"
    return sqlite3.connect(f"{database.resolve().as_uri()}?{query}", uri=True)


def stored_revision(database: Path, *, live: bool = False) -> str | None:
    """The file's ``alembic_version``, read without changing the file."""
    connection = _read_only(database, live=live)
    try:
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'alembic_version'"
        ).fetchone()
        if table is None:
            return None
        row = connection.execute("SELECT version_num FROM alembic_version").fetchone()
        return str(row[0]) if row else None
    finally:
        connection.close()


def summary(database: Path) -> dict[str, object]:
    """How many transactions the file holds and the newest one's date."""
    connection = _read_only(database, live=False)
    try:
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'ledger_entries'"
        ).fetchone()
        if table is None:
            return {"transactions": 0, "newest_transaction": None}
        count, newest = connection.execute(
            "SELECT count(*), max(date) FROM ledger_entries"
        ).fetchone()
    finally:
        connection.close()
    return {"transactions": int(count), "newest_transaction": newest}


def check_file(database: Path, *, live: bool = False) -> Verdict:
    """Whether *database* is a midinero database this build can read.

    The lock is not checked: see :func:`inspect`. *live* reads the revision in
    a way that sees a WAL another process is writing.
    """
    if not database.is_file():
        return Verdict(False, "missing", MISSING)
    with database.open("rb") as handle:
        if handle.read(len(SQLITE_HEADER)) != SQLITE_HEADER:
            return Verdict(False, "not-midinero", NOT_MIDINERO)
    try:
        revision = stored_revision(database, live=live)
    except sqlite3.DatabaseError:
        return Verdict(False, "not-midinero", NOT_MIDINERO)
    if revision is None:
        return Verdict(False, "not-midinero", NOT_MIDINERO)
    if revision not in _known_revisions():
        return Verdict(False, "newer", NEWER)
    return Verdict(True)


def inspect(database: Path) -> Verdict:
    """Whether *database* may be opened (and migrated forward) by this build."""
    verdict = check_file(database)
    if not verdict.ok:
        return verdict
    if in_use(database):
        return Verdict(False, "in-use", IN_USE)
    return Verdict(True)


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 2 or arguments[0] not in {"check", "hold"}:
        print("usage: python -m app.dbfile check|hold <path>", file=sys.stderr)
        return 2
    mode, database = arguments[0], Path(arguments[1]).expanduser()
    if mode == "hold":
        return hold(database)
    verdict = inspect(database)
    line: dict[str, object] = asdict(verdict)
    if verdict.ok:
        try:
            line |= summary(database)
        except sqlite3.DatabaseError:
            line |= {"transactions": None, "newest_transaction": None}
    print(json.dumps(line))
    return 0 if verdict.ok else 1


def hold(database: Path) -> int:
    """Lock *database* and keep it locked until stdin closes, or refuse at once.

    The verdict line is printed only once the lock is held, so a caller that
    reads ``ok`` knows no backend can open the file until it closes our stdin
    (or this process dies, which releases the lock too).
    """
    try:
        lock = acquire(database)
    except DatabaseInUseError:
        print(json.dumps(asdict(Verdict(False, "in-use", IN_USE))), flush=True)
        return 1
    try:
        print(json.dumps(asdict(Verdict(True))), flush=True)
        sys.stdin.buffer.read()
    finally:
        lock.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
