"""Pure cadence derivations for recurring bills & deposits (Phase 0).

The MS Money cadence and liveness logic. These functions are pure: no ``db``
imports and no I/O, so
they are unit-tested to 100% line coverage without a database
(``docs/testing.md`` doctrine).

The app stores a stable **frequency key** on ``recurring_items.frequency``
(independent of Money's raw ``frq``/``cFrqInst`` columns) and derives
everything else here: the canonical label, the period length in days (used by
liveness), calendar stepping, and series liveness.
"""

from __future__ import annotations

import calendar
import datetime
from dataclasses import dataclass

# Money's period-unit codes: 0=one-time, 1=day, 2=week,
# 3=month, 4=quarter, 5=year. ``cfrqinst`` is instances *per* unit, so it
# divides: 0.5 means every other period, 2.0 means twice per period.
_PERIOD_DAYS: dict[str, float] = {
    "1": 1.0,
    "2": 7.0,
    "3": 30.44,
    "4": 91.31,
    "5": 365.25,
}
_MONTH_STEPS: dict[str, int] = {"3": 1, "4": 3, "5": 12}

# Liveness is derived from posted history, never stored (schema.liveness()).
GRACE_DAYS = 45
PERIODS_BEFORE_LAPSED = 2

STATUS_ACTIVE = "active"
STATUS_LAPSED = "lapsed"
STATUS_ENDED = "ended"
STATUS_NEVER = "never used"


@dataclass(frozen=True)
class Frequency:
    """A discrete recurrence option: ``key`` -> Money unit + instances/unit.

    ``months`` is an optional calendar-month step override for month-based
    frequencies that have no single Money unit code (every 4 / every 6
    months): when set and ``cfrqinst == 1.0``, ``step_date`` advances by that
    many calendar months (with month-end clamping) instead of by the unit code.
    """

    key: str
    label: str
    frq: str
    cfrqinst: float
    months: int | None = None

    @property
    def period_days(self) -> float | None:
        """Length of one period in days, or ``None`` for a one-time series."""
        if self.frq == "0":
            return None
        if self.months is not None:
            return _PERIOD_DAYS["3"] * self.months
        base = _PERIOD_DAYS.get(self.frq)
        if base is None or self.cfrqinst == 0:
            return None
        return base / self.cfrqinst


# The canonical frequency set. Keys are stable identifiers; labels are the
# Bills-summary wording carried over from Money's own screen.
FREQUENCIES: dict[str, Frequency] = {
    f.key: f
    for f in (
        Frequency("once", "Only once", "0", 1.0),
        Frequency("daily", "Daily", "1", 1.0),
        Frequency("weekly", "Weekly", "2", 1.0),
        Frequency("biweekly", "Every other week", "2", 0.5),
        Frequency("semimonthly", "Twice a month", "3", 2.0),
        Frequency("monthly", "Monthly", "3", 1.0),
        Frequency("bimonthly", "Every other month", "3", 0.5),
        Frequency("quarterly", "Every three months", "4", 1.0),
        Frequency("every4months", "Every 4 months", "3", 1.0, months=4),
        Frequency("semiannual", "Twice a year", "5", 2.0),
        Frequency("every6months", "Every 6 months", "3", 1.0, months=6),
        Frequency("yearly", "Yearly", "5", 1.0),
    )
}


def frequency(key: str) -> Frequency:
    """Look up a frequency by its stable key, raising on an unknown key.

    This rejects garbage stored in ``recurring_items.frequency`` at the
    pure-derivation boundary instead of letting a bad key silently produce a
    wrong cadence downstream.
    """
    if key not in FREQUENCIES:
        raise ValueError(f"unknown frequency key: {key!r}")
    return FREQUENCIES[key]


def cadence(key: str) -> tuple[str, float | None]:
    """Return ``(label, period_in_days)`` for a frequency key.

    ``period`` is ``None`` for a one-time series.
    """
    f = frequency(key)
    return f.label, f.period_days


def add_months(
    d: datetime.date, n: int, anchor_day: int | None = None
) -> datetime.date:
    """Calendar-month arithmetic, clamped to the end of a short month.

    Money steps monthly and yearly schedules by calendar, not by 30.44 days:
    2026-07-31 with one monthly step must land on 2026-08-31, never overflow.
    """
    month = d.month - 1 + n
    year = d.year + month // 12
    month = month % 12 + 1
    return datetime.date(
        year, month, min(anchor_day or d.day, calendar.monthrange(year, month)[1])
    )


def step_date(
    d: datetime.date | None, key: str, n: int = 1, *, anchor_day: int | None = None
) -> datetime.date | None:
    """Advance a due date ``d`` by ``n`` scheduled periods.

    Returns ``d`` unchanged for a one-time series or when ``n <= 0`` (nothing
    to step). Date stepping uses calendar months for month/quarter/year
    frequencies and fixed day counts otherwise, mirroring
    ``schema.step_date``.
    """
    f = frequency(key)
    if d is None or n <= 0 or f.frq == "0":
        return d
    if f.months is not None and f.cfrqinst == 1.0:
        return add_months(d, f.months * n, anchor_day)
    if f.cfrqinst == 1.0 and f.frq in _MONTH_STEPS:
        return add_months(d, _MONTH_STEPS[f.frq] * n, anchor_day)
    if f.cfrqinst == 1.0 and f.frq in ("1", "2"):
        return d + datetime.timedelta(days=round(_PERIOD_DAYS[f.frq] * n))
    # Sub-month frequencies (twice a month, every other week) have no clean
    # calendar form; fall back to the day-count period.
    return d + datetime.timedelta(days=round(_PERIOD_DAYS[f.frq] / f.cfrqinst * n))


def end_step(key: str) -> tuple[int, int]:
    """The ``(months, days)`` of one occurrence step, for the end-date hint.

    Mirrors :func:`step_date` so a client can project the last occurrence of a
    finite series without re-implementing cadence: apply ``months`` with
    calendar month-end clamping, then ``days``. Both are ``0`` for a one-time
    series (which never advances).
    """
    f = frequency(key)
    if f.frq == "0":
        return 0, 0
    if f.months is not None and f.cfrqinst == 1.0:
        return f.months, 0
    if f.cfrqinst == 1.0 and f.frq in _MONTH_STEPS:
        return _MONTH_STEPS[f.frq], 0
    return 0, round(_PERIOD_DAYS[f.frq] / f.cfrqinst)


def liveness(
    asof: datetime.date,
    last_posted: datetime.date | None,
    next_due: datetime.date | None,
    end_date: datetime.date | None,
    period_days: float | None,
) -> str:
    """Classify a recurring series from history and schedule, not stored flags.

    Mirrors ``schema.liveness``: a series is ``active`` if it posted recently
    enough for its cadence or has a due date in the future, and ``ended`` if
    its end date has passed and it is no longer fresh. ``period_days`` is the
    cadence period length (``None`` for one-time / unknowable).
    """
    ended = bool(end_date and end_date < asof)
    fresh = bool(
        last_posted
        and period_days
        and (asof - last_posted).days
        <= PERIODS_BEFORE_LAPSED * period_days + GRACE_DAYS
    )
    scheduled = bool(next_due and next_due >= asof and not ended)
    if ended and not fresh:
        return STATUS_ENDED
    if fresh or scheduled:
        return STATUS_ACTIVE
    return STATUS_LAPSED if last_posted else STATUS_NEVER
