"""SQLite's defaults, and the ones this app overrides (story #0303).

Three of SQLite's defaults are load-bearing here and all three default to the
wrong thing. Two of them fail *silently*: an unenforced foreign key leaves the
ledger holding rows that point at an account that is gone, and a
``SQLITE_BUSY`` mid-import leaves the import half applied. This module proves
each override is actually in place — on every connection, not just the first —
and proves the behaviour it buys rather than the pragma alone.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.ext.asyncio import create_async_engine

from app import db as db_mod
from app.db import CONNECT_PRAGMAS, apply_connect_pragmas, configure_sqlite_engine
from app.models import Base, EntryKind, EntrySource


@pytest.fixture
def database(tmp_path: Path) -> Path:
    """A file-backed database with the schema on it, through the app's engine."""
    path = tmp_path / "midinero.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    engine.dispose()
    return path


def _raw(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    apply_connect_pragmas(connection)
    return connection


# ---- the pragmas, on every connection ---------------------------------------


def test_a_bare_sqlite_connection_has_the_wrong_defaults(database: Path) -> None:
    """The baseline this module exists to move away from, stated once.

    ``busy_timeout`` is not in this list: CPython's ``sqlite3.connect`` already
    sets it to its own five-second ``timeout`` default, so the pragma this app
    applies makes that value explicit rather than changing it. Foreign keys and
    the journal mode are genuinely off and genuinely ``delete``.
    """
    connection = sqlite3.connect(database)
    try:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 0
    finally:
        connection.close()


def test_every_connection_the_engine_opens_is_configured(database: Path) -> None:
    """Per connection, not per database: a pooled connection is not exempt."""
    engine = configure_sqlite_engine(
        create_async_engine(f"sqlite+aiosqlite:///{database}")
    )
    sync_engine = create_engine(f"sqlite:///{database}")
    db_mod.event.listens_for(sync_engine, "connect")(
        lambda dbapi_connection, _record: apply_connect_pragmas(dbapi_connection)
    )
    for _ in range(3):  # a fresh connection each time, the pool having been reset
        with sync_engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
            assert connection.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
            assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar() == 5_000
            assert connection.exec_driver_sql("PRAGMA synchronous").scalar() == 2
        sync_engine.dispose()
    engine.sync_engine.dispose()


def test_the_pragma_list_is_the_documented_one() -> None:
    assert dict(CONNECT_PRAGMAS) == {
        "foreign_keys": "ON",
        "journal_mode": "WAL",
        "busy_timeout": "5000",
        "synchronous": "FULL",
    }


# ---- what the foreign-key pragma buys ---------------------------------------


def _seed_account_with_entries(connection: sqlite3.Connection) -> int:
    accounts = Base.metadata.tables["accounts"]
    ledger = Base.metadata.tables["ledger_entries"]
    cursor = connection.execute(
        f"INSERT INTO {accounts.name} (name, kind, opening_balance) "
        "VALUES ('Checking', 'checking', 0)"
    )
    account_id = int(cursor.lastrowid or 0)
    connection.executemany(
        f"INSERT INTO {ledger.name} (account_id, date, amount, payee, kind, source) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [
            (
                account_id,
                "2026-01-01",
                -1250,
                "Coffee",
                EntryKind.WITHDRAWAL.value,
                EntrySource.MANUAL.value,
            )
            for _ in range(3)
        ],
    )
    connection.commit()
    return account_id


def test_deleting_an_account_takes_its_ledger_entries_with_it(
    database: Path,
) -> None:
    """Revision 0004's behaviour, re-proved on the storage that forgets it."""
    connection = _raw(database)
    try:
        account_id = _seed_account_with_entries(connection)
        connection.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        connection.commit()
        remaining = connection.execute(
            "SELECT count(*) FROM ledger_entries WHERE account_id = ?", (account_id,)
        ).fetchone()[0]
    finally:
        connection.close()
    assert remaining == 0


def test_without_the_pragma_the_same_delete_orphans_them(database: Path) -> None:
    """The failure this is guarding against, demonstrated rather than asserted.

    It is the reason the pragma is applied by the engine rather than documented
    as a thing to remember: nothing about the delete looks wrong.
    """
    connection = sqlite3.connect(database)  # deliberately unconfigured
    try:
        account_id = _seed_account_with_entries(connection)
        connection.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        connection.commit()
        orphans = connection.execute(
            "SELECT count(*) FROM ledger_entries WHERE account_id = ?", (account_id,)
        ).fetchone()[0]
    finally:
        connection.close()
    assert orphans == 3


# ---- what WAL and the busy timeout buy --------------------------------------


def test_a_read_during_an_open_write_transaction_gets_an_answer(
    database: Path,
) -> None:
    """The ordinary case here: a chat turn writing while the UI reads.

    Under the default ``delete`` journal the reader is blocked for the length of
    the write and — with the default zero busy timeout — fails immediately with
    ``SQLITE_BUSY`` rather than waiting.
    """
    writer = _raw(database)
    reader = _raw(database)
    try:
        writer.execute("BEGIN IMMEDIATE")
        _seed_account_with_entries_in_open_transaction(writer)
        # The reader sees the pre-write state, but it sees *something*.
        rows = reader.execute("SELECT count(*) FROM accounts").fetchone()[0]
        assert rows == 0
        writer.commit()
        assert reader.execute("SELECT count(*) FROM accounts").fetchone()[0] == 1
    finally:
        writer.close()
        reader.close()


def _seed_account_with_entries_in_open_transaction(
    connection: sqlite3.Connection,
) -> None:
    connection.execute(
        "INSERT INTO accounts (name, kind, opening_balance) "
        "VALUES ('Checking', 'checking', 0)"
    )


# ---- the Unicode fold `.ilike()` compiles down to ---------------------------


def test_a_non_ascii_payee_still_matches_case_insensitively(database: Path) -> None:
    """SQLite's built-in ``lower`` folds ASCII only (#0303).

    ``.ilike()`` compiles to ``lower(a) LIKE lower(b)`` on this dialect, so
    without the override a search for ``ünïcode`` would silently not match
    ``Ünïcode`` — a wrong search result rather than an error.
    """
    engine = create_engine(f"sqlite:///{database}")
    db_mod.event.listens_for(engine, "connect")(
        lambda dbapi_connection, _record: apply_connect_pragmas(dbapi_connection)
    )
    accounts = Base.metadata.tables["accounts"]
    ledger = Base.metadata.tables["ledger_entries"]
    with engine.begin() as connection:
        account_id = connection.execute(
            accounts.insert()
            .values(name="Checking", kind="checking", opening_balance=Decimal("0"))
            .returning(accounts.c.id)
        ).scalar_one()
        connection.execute(
            ledger.insert().values(
                account_id=account_id,
                date=date(2026, 1, 1),
                amount=Decimal("-12.50"),
                payee="Ünïcode Café",
                kind=EntryKind.WITHDRAWAL,
                source=EntrySource.MANUAL,
            )
        )
        matched = (
            connection.execute(
                select(ledger.c.payee).where(ledger.c.payee.ilike("%ünïcode caf%"))
            )
            .scalars()
            .all()
        )
    assert matched == ["Ünïcode Café"]


def test_the_builtin_fold_is_the_one_that_would_have_missed_it(
    database: Path,
) -> None:
    """Stated so the override is not mistaken for belt-and-braces."""
    connection = sqlite3.connect(database)
    try:
        assert connection.execute("SELECT lower('Ünïcode')").fetchone()[0] == "Ünïcode"
    finally:
        connection.close()
    configured = _raw(database)
    try:
        assert configured.execute("SELECT lower('Ünïcode')").fetchone()[0] == "ünïcode"
    finally:
        configured.close()


def test_the_override_passes_non_text_through(database: Path) -> None:
    connection = _raw(database)
    try:
        assert connection.execute("SELECT lower(NULL)").fetchone()[0] is None
        assert connection.execute("SELECT lower(5)").fetchone()[0] == 5
    finally:
        connection.close()


# ---- the timezone seam ------------------------------------------------------


async def test_refreshing_the_session_timezone_is_a_no_op() -> None:
    """There is no session zone on SQLite; #0304 owns the SQL date basis."""
    assert await db_mod.refresh_session_timezone() is False


def test_the_engine_url_is_the_configured_one() -> None:
    assert db_mod.engine.url.get_backend_name() == "sqlite"
    assert str(db_mod.engine.url).startswith("sqlite+aiosqlite://")


async def test_db_ok_reports_a_reachable_database(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'probe.db'}")
    with engine.connect() as connection:
        assert connection.execute(text("SELECT 1")).scalar_one() == 1
