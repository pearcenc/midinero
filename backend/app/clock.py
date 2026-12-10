"""The application's single date basis.

Every "what day is it" question in the app — a recurring item's overdue days,
a forecast's first day, a HELOC snapshot's age — is answered from the stored
``local_timezone`` setting (:mod:`app.runtime_settings`), never from the
process's ambient locale and never from the database session's timezone.

The reason is bug #0190. ``date.today()`` returns the *server's* local date
while PostgreSQL's ``CURRENT_DATE`` returns the *session's*, and the two
disagree for the hours between the local midnight and UTC's. The app read one
and the ``agent_reporting`` views read the other, so for four hours every
evening the chat agent was told a bill was a day more overdue than the UI
showed. One named basis, used by both sides, is the fix: this module for
Python, ``agent_reporting.local_today()`` for SQL (see ``docs/database.md``).

Since story #0199 the zone is a *stored* setting, changed from the Settings
page without a restart, which raises the stakes on that agreement: both sides
have to follow the change, not just Python. They do, from opposite ends of the
same row — this module reads the snapshot :mod:`app.runtime_settings` refreshes
per request, and ``agent_reporting.local_today()`` selects the column itself
(migration 0041), so a save moves both answers at once and no settings write
runs DDL.

Callers use :func:`today`; ``datetime.date.today()`` is not used anywhere in
``app/`` outside the self-contained MS Money importer, and a test enforces that.
"""

from __future__ import annotations

import datetime
from zoneinfo import ZoneInfo

from app import runtime_settings

DEFAULT_TIMEZONE = runtime_settings.DEFAULTS.local_timezone


def timezone_name() -> str:
    """The stored IANA zone name that grounds every local date."""
    return runtime_settings.current().local_timezone


def local_zone() -> ZoneInfo:
    """The configured zone as a :class:`~zoneinfo.ZoneInfo`."""
    return ZoneInfo(timezone_name())


def now() -> datetime.datetime:
    """The current instant, as an aware datetime in the configured zone."""
    return datetime.datetime.now(local_zone())


def sql_timezone_literal() -> str:
    """The configured zone as a quoted SQL string literal.

    The single place the zone crosses into SQL: the session ``timezone`` the app
    puts on its own connections, so a bare ``CURRENT_DATE`` in application SQL
    means the day this module means. The reporting schema does not use it —
    ``agent_reporting.local_today()`` reads the stored column directly, which is
    what lets a reader the app never configured get the same answer.
    """
    return "'" + timezone_name().replace("'", "''") + "'"


def today(*, at: datetime.datetime | None = None) -> datetime.date:
    """The local date — the app's ``asof`` for every derivation.

    ``at`` converts a specific instant instead of reading the clock, which is
    what lets a test pin the case the bug lived in: an instant that is already
    tomorrow in UTC and still today locally.
    """
    if at is None:
        return now().date()
    return at.astimezone(local_zone()).date()
