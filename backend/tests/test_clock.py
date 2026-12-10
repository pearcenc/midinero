"""Unit tests for the app's single date basis (bug #0190)."""

from __future__ import annotations

import datetime
import re
from pathlib import Path
from typing import Any

from app import clock

_APP_DIR = Path(__file__).resolve().parents[1] / "app"
# The MS Money importer is self-contained and takes its ``asof`` from its
# caller; ``app/clock.py`` is the basis itself.
_ALLOWED_TODAY_CALLERS = {"clock.py", "mnymoney"}


def test_today_uses_the_configured_zone_not_utc() -> None:
    # 00:30 UTC on the 31st is 20:30 on the 30th in New York. Reading the date
    # from UTC — as ``agent_reporting`` did — moves every derivation a day on.
    instant = datetime.datetime(2026, 8, 31, 0, 30, tzinfo=datetime.UTC)
    assert clock.today(at=instant) == datetime.date(2026, 8, 30)
    assert instant.date() == datetime.date(2026, 8, 31)


def test_today_follows_the_stored_zone(stored_settings: Any) -> None:
    """The zone is a stored setting since #0199, not an import-time constant."""
    instant = datetime.datetime(2026, 8, 31, 0, 30, tzinfo=datetime.UTC)
    stored_settings(local_timezone="UTC")
    assert clock.timezone_name() == "UTC"
    assert clock.today(at=instant) == datetime.date(2026, 8, 31)


def test_now_and_today_agree() -> None:
    current = clock.now()
    assert current.tzinfo is not None
    assert clock.today(at=current) == current.date()


def test_sql_timezone_literal_is_quoted(stored_settings: Any) -> None:
    stored_settings(local_timezone="America/New_York")
    assert clock.sql_timezone_literal() == "'America/New_York'"
    # The API rejects a name like this, but the quoting is what keeps the
    # literal safe regardless of how a value reached the row.
    stored_settings(local_timezone="O'Hare/Nonsense")
    assert clock.sql_timezone_literal() == "'O''Hare/Nonsense'"


def test_no_module_reads_the_ambient_date() -> None:
    """``date.today()`` is how the two halves drifted apart; keep it out.

    A caller that reaches for the process's local date bypasses
    ``local_timezone`` and silently reintroduces #0190 for whatever it derives.
    """
    pattern = re.compile(r"\bdate\.today\(\)")
    offenders = [
        str(path.relative_to(_APP_DIR))
        for path in _APP_DIR.rglob("*.py")
        if not any(part in _ALLOWED_TODAY_CALLERS for part in path.parts)
        and pattern.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
