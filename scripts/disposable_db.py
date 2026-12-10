"""The one rule that survived the four-database model (story #0301).

`scripts/lib/db.sh` existed to answer one question — *which server am I about
to touch* — and it answered it with `db_require_not_prod`, a host check over
four resolved URLs. There is no server now, and no second database a test could
reach by accident, so the question is gone.

What is **not** gone is the rule underneath it: **a test must never open the
database somebody actually uses.** On one file that is a path question rather
than a host question, and this module is where it is answered, once:

> A database a test may open is a SQLite file whose name ends in
> ``.test.db``, or an in-memory one.

That is deliberately a rule about the *name*, not about the directory. A
directory rule ("under a temp dir") admits a real database somebody moved, and
depends on a `TMPDIR` a caller controls. A name rule cannot be satisfied by
accident: the application's own file is ``midinero.db``, every documented
example is ``midinero.db``, and nothing that matters is called ``*.test.db``.

The rule has a second half since #0425: **or the settings file somebody
uses.** App-wide settings live in a JSON file, and a test that changes one
writes it. A settings file a test may touch is named ``*.test.json``, for the
same reason.

The rule covers backups too (#0452): **a test never backs up or restores a
database somebody uses.** A backup's source and destination are both files a
test may touch only when named ``*.test.db``, and a backup of a test database
keeps that suffix. The runners and ``backend/tests/conftest.py`` set
``MIDINERO_DISPOSABLE_ONLY=1``, under which ``app.backup`` refuses any other
name; :func:`require_disposable_file` is the same rule for a path.

It is enforced in two places, both of which have to agree with this one:

* the backend and browser suites in `scripts/run_tests.py`,
  which refuse before they delete anything, and
* `backend/tests/conftest.py`, which refuses at collection — so a stray
  ``MIDINERO_DATABASE_URL`` export cannot be quietly emptied by the autouse
  cleanup fixtures.
"""

from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

#: A database file a test is allowed to create, fill and delete.
DISPOSABLE_SUFFIX = ".test.db"

#: A settings file a test is allowed to create, write and delete (#0425).
SETTINGS_SUFFIX = ".test.json"

#: SQLAlchemy spellings of "no file at all", which nothing can lose.
IN_MEMORY = frozenset({"", ":memory:"})


class NotDisposableError(RuntimeError):
    """A test path resolved to a database it is not allowed to touch."""


def is_sqlite(url: str) -> bool:
    """Whether *url* is a SQLite URL at all — the only kind this app has."""
    return urlsplit(url.strip()).scheme.startswith("sqlite")


def database_path(url: str) -> Path | None:
    """The file a SQLite URL names, or ``None`` when it names no file.

    ``None`` is an in-memory database, which has nothing to lose. Follows
    SQLAlchemy's spelling: ``sqlite:///relative.db`` and
    ``sqlite:////absolute.db``.
    """
    location = unquote(urlsplit(url.strip()).path)
    if location.startswith("//"):
        location = location[1:]  # sqlite:////abs -> /abs
    else:
        location = location.lstrip("/")  # sqlite:///rel -> rel
    return None if location in IN_MEMORY else Path(location)


def is_disposable(url: str) -> bool:
    """Whether *url* names a database a test may create, fill and delete."""
    if not is_sqlite(url):
        return False
    path = database_path(url)
    return path is None or path.name.endswith(DISPOSABLE_SUFFIX)


def require_disposable(url: str) -> str:
    """Return *url*, or raise before the caller touches anything."""
    if is_disposable(url):
        return url
    if not is_sqlite(url):
        raise NotDisposableError(
            f"refusing to run a test against {url!r}: this app has one SQLite "
            "file and nothing else (#0303), so a URL naming another kind of "
            "database is a leftover, not a target."
        )
    raise NotDisposableError(
        f"refusing to run a test against {url!r}: a test database file must be "
        f"named '*{DISPOSABLE_SUFFIX}' (or be in memory), because a test path "
        "empties and recreates what it is given. The application's own file is "
        "'midinero.db' and is never it."
    )


def is_disposable_file(path: str | Path) -> bool:
    """Whether *path* names a database file a test may copy or restore (#0452)."""
    return Path(path).name.endswith(DISPOSABLE_SUFFIX)


def require_disposable_file(path: str | Path) -> Path:
    """Return *path*, or raise before a test backs it up or restores it."""
    if is_disposable_file(path):
        return Path(path)
    raise NotDisposableError(
        f"refusing to back up or restore {str(path)!r} under test: a backup's "
        f"source and destination must be named '*{DISPOSABLE_SUFFIX}'."
    )


#: Set by the runners so ``app.backup`` copies only disposable files (#0452).
DISPOSABLE_ONLY_VARIABLE = "MIDINERO_DISPOSABLE_ONLY"


def is_disposable_settings(path: str | Path) -> bool:
    """Whether *path* names a settings file a test may write (#0425)."""
    return Path(path).name.endswith(SETTINGS_SUFFIX)


def require_disposable_settings(path: str | Path) -> Path:
    """Return *path*, or raise before the caller writes a settings file."""
    if is_disposable_settings(path):
        return Path(path)
    raise NotDisposableError(
        f"refusing to run a test with settings file {str(path)!r}: a test "
        f"settings file must be named '*{SETTINGS_SUFFIX}', because a test "
        "writes the settings it is given. The application's own file is "
        "'settings.json' and is never it."
    )


def main() -> int:
    """The shell runners' gate.

    ``python scripts/disposable_db.py <database-url>`` checks a database, and
    ``python scripts/disposable_db.py --settings <path>`` a settings file.
    """
    arguments = sys.argv[1:]
    usage = "usage: disposable_db.py <database-url> | --settings <path>"
    try:
        if len(arguments) == 2 and arguments[0] == "--settings":
            require_disposable_settings(arguments[1])
        elif len(arguments) == 1:
            require_disposable(arguments[0])
        else:
            print(usage, file=sys.stderr)
            return 2
    except NotDisposableError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
