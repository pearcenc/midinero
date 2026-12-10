"""Unit tests for the pure occurrence scheduling derivations (100% coverage)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.cadence import FREQUENCIES
from app.recurring import (
    advance,
    effective_amount,
    next_occurrence,
    occurrence_amount,
    occurrence_dates,
    overdue_days,
    pending_after_elapsed,
    surviving_override_dates,
)


def test_next_occurrence_monthly() -> None:
    assert next_occurrence(date(2026, 1, 15), "monthly") == date(2026, 2, 15)


def test_next_occurrence_clamps_month_end() -> None:
    # Monthly stepping carries the month-end clamp through the advance.
    assert next_occurrence(date(2026, 1, 31), "monthly") == date(2026, 2, 28)


def test_next_occurrence_once_is_none() -> None:
    assert next_occurrence(date(2026, 1, 15), "once") is None


def test_advance_steps_seq_and_date() -> None:
    assert advance(date(2026, 1, 15), 0, "monthly") == (date(2026, 2, 15), 1)
    assert advance(date(2026, 12, 5), 3, "weekly") == (date(2026, 12, 12), 4)


def test_advance_once_is_none() -> None:
    assert advance(date(2026, 1, 15), 0, "once") is None


def test_overdue_days_positive_when_past() -> None:
    assert overdue_days(date(2026, 1, 10), date(2026, 1, 1)) == 9


def test_overdue_days_zero_when_today_or_future() -> None:
    assert overdue_days(date(2026, 1, 1), date(2026, 1, 1)) == 0
    assert overdue_days(date(2026, 1, 1), date(2026, 1, 15)) == 0


def test_overdue_days_zero_when_missing_due() -> None:
    assert overdue_days(date(2026, 1, 1), None) == 0


def test_occurrence_dates_needs_a_bound() -> None:
    with pytest.raises(ValueError, match="limit or an until"):
        occurrence_dates(date(2026, 1, 15), "monthly")


def test_occurrence_dates_stops_at_limit() -> None:
    # A finite series' count includes the seed (#0324).
    assert occurrence_dates(date(2026, 1, 15), "monthly", limit=3) == [
        date(2026, 1, 15),
        date(2026, 2, 15),
        date(2026, 3, 15),
    ]


def test_occurrence_dates_stops_after_until() -> None:
    assert occurrence_dates(date(2026, 1, 15), "monthly", until=date(2026, 3, 14)) == [
        date(2026, 1, 15),
        date(2026, 2, 15),
    ]


def test_occurrence_dates_takes_the_tighter_bound() -> None:
    dates = occurrence_dates(
        date(2026, 1, 1), "weekly", limit=10, until=date(2026, 1, 15)
    )
    assert dates == [date(2026, 1, 1), date(2026, 1, 8), date(2026, 1, 15)]


def test_occurrence_dates_one_time_series_has_one() -> None:
    assert occurrence_dates(date(2026, 1, 15), "once", limit=5) == [date(2026, 1, 15)]


def test_occurrence_dates_zero_limit_is_empty() -> None:
    assert occurrence_dates(date(2026, 1, 15), "monthly", limit=0) == []


# ---- overrides (#0318) --------------------------------------------------------


def test_occurrence_dates_chains_next_occurrence() -> None:
    # Calendar stepping preserves the seed day through a short month.
    assert occurrence_dates(date(2026, 1, 31), "monthly", limit=3) == [
        date(2026, 1, 31),
        date(2026, 2, 28),
        date(2026, 3, 31),
    ]


def test_effective_amount_prefers_the_override() -> None:
    overrides = {date(2026, 12, 1): Decimal("180.00")}
    assert effective_amount(Decimal("120.00"), overrides, date(2026, 12, 1)) == Decimal(
        "180.00"
    )
    assert effective_amount(Decimal("120.00"), overrides, date(2026, 11, 1)) == Decimal(
        "120.00"
    )


def test_occurrence_amount_recorded_then_override_then_series() -> None:
    series = Decimal("120.00")
    assert occurrence_amount(Decimal("99.00"), series, Decimal("180.00")) == Decimal(
        "99.00"
    )
    assert occurrence_amount(None, series, Decimal("180.00")) == Decimal("180.00")
    assert occurrence_amount(None, series, None) == series


def test_surviving_overrides_on_an_unchanged_schedule_all_survive() -> None:
    dates = [date(2026, 3, 1), date(2026, 6, 1)]
    assert surviving_override_dates(dates, date(2026, 1, 1), "monthly", None) == set(
        dates
    )


def test_surviving_overrides_drop_dates_a_frequency_change_strands() -> None:
    dates = [date(2026, 2, 1), date(2026, 3, 1)]
    kept = surviving_override_dates(dates, date(2026, 1, 1), "bimonthly", None)
    # Bimonthly steps 61 days: Jan 1 -> Mar 3, so neither date survives.
    assert kept == frozenset()


def test_surviving_overrides_respect_remaining_count() -> None:
    dates = [date(2026, 2, 1), date(2026, 4, 1)]
    # Three occurrences left (Jan, Feb, Mar) — the April override is stranded.
    assert surviving_override_dates(dates, date(2026, 1, 1), "monthly", 3) == {
        date(2026, 2, 1)
    }


def test_surviving_overrides_without_a_seed_or_dates() -> None:
    assert surviving_override_dates([date(2026, 1, 1)], None, "monthly", None) == (
        frozenset()
    )
    assert surviving_override_dates([], date(2026, 1, 1), "monthly", None) == (
        frozenset()
    )


@given(
    seed=st.dates(min_value=date(2020, 1, 1), max_value=date(2035, 1, 1)),
    key=st.sampled_from(sorted(k for k in FREQUENCIES if k != "once")),
    steps=st.integers(min_value=1, max_value=30),
)
def test_advancing_reaches_the_listed_date_so_an_override_carries(
    seed: date, key: str, steps: int
) -> None:
    """Enter and skip advance through ``advance``; the dialog and the forecast
    list dates through ``occurrence_dates``. They must agree step for step, or an
    override keyed on a listed date would never become the pending one."""
    listed = occurrence_dates(seed, key, limit=steps + 1)
    due, seq = seed, 0
    for _ in range(steps):
        nxt = advance(due, seq, key, seed.day)
        assert nxt is not None
        due, seq = nxt
    assert due == listed[-1]
    overrides = {listed[-1]: Decimal("7.77")}
    assert effective_amount(Decimal("1.00"), overrides, due) == Decimal("7.77")


@given(
    seed=st.dates(min_value=date(2020, 1, 1), max_value=date(2035, 1, 1)),
    key=st.sampled_from(sorted(FREQUENCIES)),
    offsets=st.lists(st.integers(min_value=0, max_value=800), max_size=6),
    count=st.one_of(st.none(), st.integers(min_value=1, max_value=24)),
)
def test_every_survivor_is_a_scheduled_date(
    seed: date, key: str, offsets: list[int], count: int | None
) -> None:
    dates = [seed + timedelta(days=o) for o in offsets]
    kept = surviving_override_dates(dates, seed, key, count)
    horizon = max(dates, default=seed)
    assert kept == set(dates) & set(
        occurrence_dates(seed, key, limit=count, until=horizon)
    )


@pytest.mark.parametrize("day", [29, 30, 31])
def test_calendar_series_recovers_after_february(day: int) -> None:
    dates = occurrence_dates(date(2026, 1, day), "monthly", limit=4)
    assert dates == [
        date(2026, 1, day),
        date(2026, 2, 28),
        date(2026, 3, day),
        date(2026, 4, min(day, 30)),
    ]
    assert (
        occurrence_dates(date(2026, 2, 28), "monthly", limit=3, anchor_day=day)
        == dates[1:]
    )


@pytest.mark.parametrize(
    "key, seed, count, expected",
    [
        ("quarterly", date(2025, 11, 30), 3, date(2026, 5, 30)),
        ("every4months", date(2025, 10, 31), 3, date(2026, 6, 30)),
        ("every6months", date(2025, 8, 31), 3, date(2026, 8, 31)),
        ("yearly", date(2024, 2, 29), 5, date(2028, 2, 29)),
    ],
)
def test_other_calendar_cadences_preserve_anchor(
    key: str, seed: date, count: int, expected: date
) -> None:
    assert occurrence_dates(seed, key, limit=count)[-1] == expected


@pytest.mark.parametrize(
    ("seed", "key", "remaining", "asof", "anchor", "expected"),
    [
        (None, "monthly", None, date(2026, 5, 1), None, (None, None)),
        (
            date(2026, 1, 31),
            "monthly",
            None,
            date(2026, 3, 1),
            None,
            (date(2026, 3, 31), None),
        ),
        (date(2026, 2, 28), "monthly", 3, date(2026, 4, 1), 31, (date(2026, 4, 30), 1)),
        (date(2026, 1, 1), "weekly", 2, date(2026, 5, 1), None, (None, 0)),
        (date(2026, 1, 1), "once", None, date(2026, 5, 1), None, (None, None)),
        (date(2026, 5, 1), "monthly", 2, date(2026, 5, 1), None, (date(2026, 5, 1), 2)),
        (date(2026, 6, 1), "monthly", 0, date(2026, 5, 1), None, (None, 0)),
    ],
)
def test_budget_only_surviving_pointer(
    seed: date | None,
    key: str,
    remaining: int | None,
    asof: date,
    anchor: int | None,
    expected: tuple[date | None, int | None],
) -> None:
    assert pending_after_elapsed(seed, key, remaining, asof, anchor) == expected


@given(st.integers(min_value=1, max_value=100), st.integers(min_value=0, max_value=100))
def test_budget_only_catchup_consumes_only_elapsed_finite_dates(
    count: int, days: int
) -> None:
    seed = date(2026, 1, 1)
    asof = seed + timedelta(days=days)
    due, remaining = pending_after_elapsed(seed, "daily", count, asof)
    assert remaining == max(count - days, 0)
    assert due == (asof if days < count else None)
    assert pending_after_elapsed(due, "daily", remaining, asof) == (due, remaining)
