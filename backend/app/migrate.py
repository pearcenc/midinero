"""Bring the database to head: ``python -m app.migrate``.

Story #0214 settles where migrations run for a deployment: **the container
entrypoint applies them, before the app is started**, unless
``MIDINERO_MIGRATE_ON_START=0`` says the operator will. Either way
:mod:`app.schema_version` refuses to serve against a schema that is not at this
build's head, so the choice cannot silently become "neither".

**The database is created here, which is where first-run setup belongs (#0311).**
A run that finds no file creates the directory under it and adopts the machine's
timezone into the settings row before anything serves; a run that finds one
changes nothing.

**The app-wide settings file is created here too (#0425).** Before Alembic
runs, a missing settings file is created. When the copy is on
(``MIDINERO_SETTINGS_COPY``, default on) and the database being migrated still
has the app-wide columns migration ``0028`` drops, their values are copied into
the new file first, validated, with defaults filling any gaps. A copy that fails
stops this run before the migration, so the database is unchanged. The desktop
shell turns the copy off for any file opened from its menu (#0426): a database
someone else made must not be able to point chat at their endpoint or turn off
the localhost token.

**One backend per file (#0426).** This run holds an exclusive lock on
``<file>.lock`` (:mod:`app.dbfile`), as a serving backend does, and refuses a
database another backend has open.

**A file behind this build is backed up first (#0458).** When the file's
revision is behind head and an automatic backups folder is configured
(``MIDINERO_BACKUP_DIR``, set by the desktop shell), this run takes an
automatic backup with reason ``upgrade`` while it holds the lock, and a failed
backup stops it before anything is migrated. Without a folder the upgrade goes
ahead and says no backup was taken. ``MIDINERO_UPGRADE_BACKUP=0`` skips the
step; the shell sets it after a restore, whose backup is already that copy.

**The advisory lock is gone (#0303).** It existed for two containers starting
against one PostgreSQL server at the same moment: Alembic has no opinion about
concurrency, and the loser of that race fails somewhere in the middle of a
schema change. One process owns one SQLite file, so there is no queue to form —
and SQLite would serialize the writes anyway, behind the ``busy_timeout`` in
:mod:`app.db`. What has *not* changed is the check that made the lock worth
having: the upgrade is verified to have landed on the expected head, and the app
refuses to serve otherwise.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import sys
from decimal import Decimal
from pathlib import Path
from typing import Final

from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from alembic import command
from app import appdir, backup, dbfile, runtime_settings, settings_file, sql_query
from app.config import settings
from app.db import configure_sqlite_engine
from app.schema_version import ALEMBIC_INI, head_revision

log = logging.getLogger(__name__)


async def _adopt_system_timezone(engine: AsyncEngine) -> str | None:
    """Set `local_timezone` from the machine, on a database that is new (#0311).

    The migration default is `America/New_York`, and it is the app's **single
    date basis** — overdue days, forecast horizons, the agent's idea of today.
    Left at that default on somebody else's machine it makes the agent and the
    UI disagree about what day it is, silently: bug #0190's condition arriving
    by a new route.

    Done here, at *creation*, rather than at every boot, because that is the one
    moment it is unambiguous. A user who deliberately chooses the default zone
    later must not have it changed out from under them on the next start, and a
    boot-time rule could not tell the two apart.
    """
    zone = appdir.system_timezone()
    if zone is None:
        return None
    async with engine.begin() as connection:
        await connection.execute(
            text("UPDATE application_settings SET local_timezone = :zone"),
            {"zone": zone},
        )
    return zone


#: The scale of each exact-decimal column the copy reads (#0302).
_MINOR_UNIT_SCALES: Final = {
    "chat_model_read_timeout_seconds": 3,
    "chat_model_idle_timeout_seconds": 3,
    "chat_turn_timeout_seconds": 3,
    "chat_sse_heartbeat_seconds": 3,
}


def _old_app_wide_values(database: Path) -> dict[str, object]:
    """The app-wide columns this database still has, as settings-file values.

    Read before Alembic touches the file. A value that no longer validates
    (a retired ``off`` sandbox, say) is left to its default with a warning.
    """
    connection = sqlite3.connect(database)
    try:
        present = {
            row[1]
            for row in connection.execute("PRAGMA table_info(application_settings)")
        }
        names = [name for name in settings_file.KEYS if name in present]
        if not names:
            return {}
        row = connection.execute(
            f"SELECT {', '.join(names)} FROM application_settings WHERE id = 1"
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        return {}
    copied: dict[str, object] = {}
    for name, raw in zip(names, row, strict=True):
        value: object = raw
        if raw is None:
            continue
        if name in _MINOR_UNIT_SCALES:
            value = Decimal(int(raw)).scaleb(-_MINOR_UNIT_SCALES[name])
        elif name == "help_dismissals":
            value = json.loads(raw)
        elif isinstance(settings_file.KEYS[name].default, bool):
            value = bool(raw)
        try:
            copied[name] = settings_file.parse(name, value)
        except runtime_settings.SettingsValidationError as exc:
            log.warning("not copying %s: %s; using the default", name, exc.message)
    return copied


def _prepare_settings_file() -> None:
    """Create a missing settings file, copying from this database if allowed."""
    if settings_file.exists():
        return
    database = sql_query.database_path(settings)
    initial: dict[str, object] = {}
    if settings.settings_copy and database is not None and database.exists():
        initial = _old_app_wide_values(database)
    settings_file.ensure(initial)
    if initial:
        log.info(
            "copied %d app-wide setting(s) into %s: %s",
            len(initial),
            settings_file.path(),
            ", ".join(sorted(initial)),
        )
    else:
        log.info("created %s with default settings", settings_file.path())


def _ensure_database_directory() -> None:
    """Create the directory the database file goes in, owner-only (#0311).

    A first run of a bundled app has no application directory at all, and
    SQLite does not create one — it fails to open. Owner-only because a
    personal finance database is not a shared file.
    """
    path = sql_query.database_path(settings)
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)


async def _upgrade() -> str:
    _ensure_database_directory()
    # Whether this run *creates* the database decides one thing below: a fresh
    # one adopts the machine's timezone, an existing one is left alone.
    created = not _database_file_exists()
    engine = configure_sqlite_engine(
        create_async_engine(settings.database_url, pool_pre_ping=True)
    )
    try:
        async with engine.connect() as connection:
            await connection.run_sync(
                lambda sync_connection: _run_alembic(sync_connection)
            )
            # Alembic does not commit when it is handed a connection: the caller
            # owns the transaction. Without this the upgrade is rolled back when
            # the connection closes and the next boot finds the schema exactly
            # where it was.
            await connection.commit()
        if created:
            zone = await _adopt_system_timezone(engine)
            if zone:
                log.info("new database: local timezone set to %s", zone)
        async with engine.connect() as connection:
            result = await connection.execute(
                text("SELECT version_num FROM alembic_version")
            )
            row = result.first()
            return str(row[0]) if row else "(none)"
    finally:
        await engine.dispose()


def _database_file_exists() -> bool:
    """Whether the configured database is a file that is already there."""
    path = sql_query.database_path(settings)
    return path is not None and path.exists()


def _run_alembic(sync_connection: object) -> None:
    """Run ``alembic upgrade head`` on the connection the caller opened.

    Handing alembic the open connection keeps the upgrade and the verification
    below on one connection to one file; letting ``env.py`` open its own would
    put them on two.
    """
    config = Config(str(ALEMBIC_INI))
    config.attributes["connection"] = sync_connection
    command.upgrade(config, "head")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    expected = head_revision()
    # One backend per file (#0426): this run holds the lock until it exits.
    database = sql_query.database_path(settings)
    try:
        lock = (
            dbfile.acquire(database, wait=dbfile.LOCK_WAIT_SECONDS)
            if database is not None
            else None
        )
    except dbfile.DatabaseInUseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        if database is not None and not _backed_up_if_behind(database, expected):
            return 1
        return _migrate(expected)
    finally:
        if lock is not None:
            lock.release()


def _backed_up_if_behind(database: Path, expected: str) -> bool:
    """Take the pre-upgrade backup when *database* is behind *expected*.

    False means the backup failed and the file must not be migrated.
    """
    if not settings.upgrade_backup or not database.is_file():
        return True
    try:
        revision = dbfile.stored_revision(database, live=True)
    except sqlite3.DatabaseError:
        return True  # not a database this run can read; the upgrade says so
    if revision is None or revision == expected:
        return True
    result = backup.automatic_backup("upgrade", database=database)
    if result.status == "unavailable":
        log.info("no backup folder is configured; upgrading without a backup")
        return True
    if result.status == "failed":
        print(
            f"error: the backup before upgrading failed: {result.message}",
            file=sys.stderr,
        )
        return False
    log.info("backed up %s to %s before upgrading", database.name, result.path)
    return True


def _migrate(expected: str) -> int:
    try:
        _prepare_settings_file()
    except Exception as exc:  # noqa: BLE001 - one clear line, database untouched
        print(f"error: settings file not created: {exc}", file=sys.stderr)
        return 1
    try:
        applied = asyncio.run(_upgrade())
    except Exception as exc:  # noqa: BLE001 - the entrypoint wants one clear line
        print(f"error: migrations failed: {exc}", file=sys.stderr)
        return 1
    if applied != expected:
        print(
            f"error: database is at {applied} after upgrading, expected {expected}",
            file=sys.stderr,
        )
        return 1
    print(f"schema at head: {applied}")
    return 0


__all__ = ["main"]


if __name__ == "__main__":
    raise SystemExit(main())
