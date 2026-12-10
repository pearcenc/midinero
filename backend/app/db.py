"""Async database engine and session factory (SQLAlchemy 2 + aiosqlite).

The application database is **one SQLite file** (story #0303). Three of
SQLite's defaults are load-bearing here and all three default to the wrong
thing, so every connection the engine opens is configured before it is used:

``PRAGMA foreign_keys=ON``
    Off by default, and **per connection**. Revision ``0004`` existed so
    deleting an account cascades to its ledger entries; with the default pragma
    that cascade silently does nothing and the ledger keeps rows pointing at an
    account that is gone. This is the one that quietly corrupts data.

``PRAGMA journal_mode=WAL``
    The default ``delete`` journal blocks readers for the length of a write. A
    chat turn holding a write transaction while the UI reads is the ordinary
    case here, so WAL — readers and one writer concurrently — is the mode that
    matches how the app is used. It is a property of the *file*, not of the
    connection, so setting it on each connect is idempotent after the first.

``PRAGMA busy_timeout=5000``
    Zero by default: a second writer fails instantly with ``SQLITE_BUSY``
    rather than waiting. Five seconds is long enough to cover any write this
    app makes (the longest is an import batch insert) and short enough that a
    genuine deadlock surfaces as an error rather than a hang.

``PRAGMA synchronous=FULL``
    WAL's default is ``NORMAL``, which can lose the last transactions on power
    loss — acceptable for a cache, not for the only copy of somebody's
    financial records. ``FULL`` costs an fsync per commit on a database one
    person writes to a few times a minute.

One more thing is registered per connection: a Unicode-aware ``lower``. SQLite's
built-in only folds ASCII, and SQLAlchemy compiles ``.ilike()`` to
``lower(a) LIKE lower(b)`` on this dialect, so without the override a ledger
search for ``ünïcode`` would silently not match ``Ünïcode`` (#0303).
"""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app import clock, reporting
from app.config import settings

#: How long a blocked writer waits before reporting ``SQLITE_BUSY``.
BUSY_TIMEOUT_MS = 5_000

#: Applied to every connection, in this order, before anything else runs.
CONNECT_PRAGMAS: tuple[tuple[str, str], ...] = (
    ("foreign_keys", "ON"),
    ("journal_mode", "WAL"),
    ("busy_timeout", str(BUSY_TIMEOUT_MS)),
    ("synchronous", "FULL"),
)


def apply_connect_pragmas(connection: sqlite3.Connection) -> None:
    """Configure one raw SQLite connection; see this module's docstring.

    Separate from the event hook so a test can drive it against a connection it
    owns, and so the list of pragmas has one definition.
    """
    cursor = connection.cursor()
    try:
        for pragma, value in CONNECT_PRAGMAS:
            cursor.execute(f"PRAGMA {pragma}={value}")
    finally:
        cursor.close()
    # Overrides SQLite's ASCII-only fold, which `.ilike()` compiles down to.
    connection.create_function("lower", 1, _unicode_lower, deterministic=True)
    # The curated reporting views call `local_today()` and `payee_key()`, so a
    # connection without them cannot even compile one (#0304). The app reads
    # those views too — the reviewed-tagging tools do — so this is not only the
    # agent's connection.
    reporting.register_functions(connection, today=clock.today)


def _unicode_lower(value: Any) -> Any:
    """``str.lower`` for text, and a pass-through for everything else."""
    return value.lower() if isinstance(value, str) else value


def configure_sqlite_engine(async_engine: AsyncEngine) -> AsyncEngine:
    """Apply :func:`apply_connect_pragmas` to every connection *async_engine* opens.

    Every engine in this application goes through here — the app's own, the one
    :mod:`app.migrate` opens, and the one ``alembic/env.py`` opens — because a
    connection that skips it is a connection with foreign keys off. A migration
    that relies on a cascade, run on such a connection, would do nothing and say
    nothing.
    """

    @event.listens_for(async_engine.sync_engine, "connect")
    def _configure(dbapi_connection: Any, _connection_record: Any) -> None:
        """Every connection, not just the first: the pragmas are per connection."""
        apply_connect_pragmas(dbapi_connection)

    return async_engine


engine = configure_sqlite_engine(
    create_async_engine(settings.database_url, pool_pre_ping=True)
)


SessionFactory = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    """Shared declarative base for all ORM models (foundation; no models yet)."""


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding a request-scoped async session."""
    async with SessionFactory() as session:
        yield session


async def refresh_session_timezone() -> bool:
    """Kept as a no-op seam while the reporting surface is rebuilt (#0304).

    On PostgreSQL this re-pointed the pool at the stored ``local_timezone`` so a
    bare ``CURRENT_DATE`` in SQL meant the same day :mod:`app.clock` means (bug
    #0190). SQLite has no session timezone to set, so there is nothing to
    refresh and nothing to dispose; the date basis is a property of the SQL a
    query writes, which is #0304's to rebuild. Python's answer is unchanged and
    still comes from :mod:`app.clock`.
    """
    return False


async def db_ok() -> bool:
    """Return True if a trivial ``SELECT 1`` succeeds against the database.

    ``/health`` uses this to report database connectivity. It never raises:
    an unreachable database simply reports ``False`` so the endpoint itself
    stays healthy (and the unit test passes without a live DB).
    """
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
