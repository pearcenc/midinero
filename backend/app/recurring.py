"""Pure occurrence scheduling derivations for recurring items (Phase 0).

These functions decide **when** the next occurrence of a schedule lands and
how overdue the current one is. Like :mod:`app.cadence`, they are pure — no
``db`` imports, no I/O — and unit-tested to 100% line coverage.

The advance math is the single source of truth shared by every later phase
that moves a series on (Phase 3,"Enter in ledger", and Phase 5/6
reconciliation accept), so it lives here, not in a router or service.

:func:`occurrence_dates` is the one enumeration of a series' future due dates:
the forecast projects exactly the dates it lists (#0324). Per-occurrence amount
overrides are keyed by due date (#0318), so the same enumeration serves the
forecast, the occurrences dialog, and the rule that decides which overrides
survive a schedule change.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable, Mapping
from decimal import Decimal

from app.cadence import Frequency, frequency, step_date


def next_occurrence(
    due_date: datetime.date, key: str, anchor_day: int | None = None
) -> datetime.date | None:
    """The due date of the next occurrence, or ``None`` for a one-time series.

    A one-time series has no next occurrence, so advance stops there. Every
    recurring frequency steps forward one period from ``due_date`` via
    :func:`app.cadence.step_date`.
    """
    f: Frequency = frequency(key)
    if f.frq == "0":
        return None
    return step_date(due_date, key, 1, anchor_day=anchor_day)


def advance(
    due_date: datetime.date, seq: int, key: str, anchor_day: int | None = None
) -> tuple[datetime.date, int] | None:
    """Compute the next ``(due_date, seq)`` after an occurrence is acted on.

    Returns ``None`` when the series cannot advance (one-time frequency), so
    callers know not to materialize another occurrence.
    """
    nxt = next_occurrence(due_date, key, anchor_day)
    if nxt is None:
        return None
    return nxt, seq + 1


def overdue_days(asof: datetime.date, due_date: datetime.date | None) -> int:
    """How many days a due date is overdue as of ``asof`` (positive only).

    Returns ``0`` when the occurrence is due today or in the future, so a
    grid's overdue flag is simply ``overdue_days(...) > 0``.
    """
    if due_date is None or due_date >= asof:
        return 0
    return (asof - due_date).days


def occurrence_dates(
    seed: datetime.date,
    key: str,
    *,
    limit: int | None = None,
    until: datetime.date | None = None,
    anchor_day: int | None = None,
) -> list[datetime.date]:
    """The series' due dates, preserving ``anchor_day`` (or the seed day).

    Stops after ``limit`` dates, after the last date on or before ``until``, or
    when a one-time series runs out. ``limit`` is a finite series'
    ``remaining_count``, which counts the seed itself (#0324). At least one bound
    is required, because a recurring schedule never ends by itself.
    """
    if limit is None and until is None:
        raise ValueError("occurrence_dates needs a limit or an until date")
    out: list[datetime.date] = []
    due: datetime.date | None = seed
    while due is not None:
        if limit is not None and len(out) >= limit:
            break
        if until is not None and due > until:
            break
        out.append(due)
        due = next_occurrence(due, key, anchor_day or seed.day)
    return out


def effective_amount(
    series_amount: Decimal,
    overrides: Mapping[datetime.date, Decimal],
    due_date: datetime.date,
) -> Decimal:
    """An occurrence's amount: its override when one exists, else the series'."""
    return overrides.get(due_date, series_amount)


def occurrence_amount(
    recorded: Decimal | None,
    series_amount: Decimal,
    override: Decimal | None,
) -> Decimal:
    """The amount to show for one occurrence row.

    ``recorded`` is what an entered or skipped occurrence was due at when it was
    resolved, and wins; a pending occurrence has none, so it reads its override,
    then the series amount.
    """
    if recorded is not None:
        return recorded
    return override if override is not None else series_amount


def surviving_override_dates(
    override_dates: Iterable[datetime.date],
    seed: datetime.date | None,
    key: str,
    remaining_count: int | None,
    anchor_day: int | None = None,
) -> frozenset[datetime.date]:
    """The override dates that still land on the schedule seeded at ``seed``.

    ``remaining_count`` counts the seed itself, as ``_advance_series`` does. A
    series with no pending seed (finished or deactivated) keeps none.
    """
    dates = set(override_dates)
    if seed is None or not dates:
        return frozenset()
    schedule = occurrence_dates(
        seed, key, limit=remaining_count, until=max(dates), anchor_day=anchor_day
    )
    return frozenset(dates.intersection(schedule))


def pending_after_elapsed(
    seed: datetime.date | None,
    key: str,
    remaining_count: int | None,
    asof: datetime.date,
    anchor_day: int | None = None,
) -> tuple[datetime.date | None, int | None]:
    """The surviving Budget Only pointer/count without writing catch-up (#0380).

    Each due date strictly before local today consumes one allowance. The same
    cadence and anchor drive persisted dismissals, forecast and reporting reads.
    """
    due = seed
    remaining = remaining_count
    anchor = anchor_day or (seed.day if seed is not None else None)
    while due is not None and due < asof and remaining != 0:
        if remaining is not None:
            remaining -= 1
        due = next_occurrence(due, key, anchor)
    return (None if remaining == 0 else due), remaining
