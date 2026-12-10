"""Unit tests for the pure cadence derivations (100% line coverage).

``app/cadence.py`` implements Money's cadence rules and must reach
100% line coverage (``docs/testing.md`` doctrine for derivation modules).
"""

from __future__ import annotations

from datetime import date

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app import cadence
from app.cadence import (
    FREQUENCIES,
    PERIODS_BEFORE_LAPSED,
    STATUS_ACTIVE,
    STATUS_ENDED,
    STATUS_LAPSED,
    STATUS_NEVER,
    Frequency,
    add_months,
    end_step,
    frequency,
    liveness,
    step_date,
)
from app.cadence import (
    cadence as cadence_pair,
)


def test_canonical_frequency_set_is_stable() -> None:
    # The canonical set ships with a label and a derivable period for each
    # recurring frequency, and exactly one "once" entry with no period.
    assert set(FREQUENCIES) == {
        "once",
        "daily",
        "weekly",
        "biweekly",
        "semimonthly",
        "monthly",
        "bimonthly",
        "quarterly",
        "every4months",
        "semiannual",
        "every6months",
        "yearly",
    }
    assert FREQUENCIES["once"].period_days is None
    for key in FREQUENCIES:
        if key != "once":
            assert FREQUENCIES[key].label
            assert FREQUENCIES[key].period_days is not None


def test_cadence_returns_label_and_period() -> None:
    label, period = cadence_pair("monthly")
    assert label == "Monthly"
    assert period == pytest.approx(30.44)
    # One-time has no period length.
    label, period = cadence_pair("once")
    assert label == "Only once"
    assert period is None


def test_frequency_unknown_key_raises() -> None:
    with pytest.raises(ValueError):
        frequency("not-a-frequency")


def test_frequency_period_days_zero_divisor() -> None:
    # A constructed Frequency with cfrqinst == 0 has an undefined period.
    f = Frequency("weekly", "Weekly", "2", 0.0)
    assert f.period_days is None


def test_frequency_period_days_unknown_unit() -> None:
    # A constructed Frequency whose unit has no day-count mapping -> None.
    f = Frequency("bogus", "Bogus", "9", 1.0)
    assert f.period_days is None


def test_add_months_clamps_short_month_end() -> None:
    # 2026-01-31 steps a calendar month and clamps to 2026-02-28 (reference pin).
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    # 2026-07-31 stays on the 31st where the target month has one.
    assert add_months(date(2026, 7, 31), 1) == date(2026, 8, 31)


def test_add_months_wraps_year() -> None:
    # November + 3 months rolls into the next year.
    assert add_months(date(2026, 11, 15), 3) == date(2027, 2, 15)
    assert add_months(date(2026, 1, 10), 12) == date(2027, 1, 10)


@st.composite
def _dates(draw) -> date:
    y = draw(st.integers(min_value=2000, max_value=2029))
    m = draw(st.integers(min_value=1, max_value=12))
    d = draw(st.integers(min_value=1, max_value=28))  # safe day for any month
    return date(y, m, d)


@given(_dates(), st.integers(min_value=-48, max_value=48))
def test_add_months_preserves_day_when_month_has_it(d: date, n: int) -> None:
    result = add_months(d, n)
    assert result.day == d.day


def test_step_date_none_or_nonpositive_returns_input() -> None:
    assert step_date(None, "monthly") is None
    d = date(2026, 3, 15)
    assert step_date(d, "monthly", 0) is d


def test_step_date_once_is_unchanged() -> None:
    d = date(2026, 3, 15)
    assert step_date(d, "once", 3) is d


def test_step_date_calendar_months_quarter_year() -> None:
    assert step_date(date(2026, 1, 15), "monthly") == date(2026, 2, 15)
    assert step_date(date(2026, 1, 15), "quarterly") == date(2026, 4, 15)
    assert step_date(date(2026, 1, 15), "yearly") == date(2027, 1, 15)
    # Month-end clamp propagates through calendar stepping.
    assert step_date(date(2026, 1, 31), "monthly") == date(2026, 2, 28)


def test_step_date_every_four_and_six_months() -> None:
    # 4-month step: Jan -> May, and month-end clamps (2026-01-31 -> 2026-05-31).
    assert step_date(date(2026, 1, 15), "every4months") == date(2026, 5, 15)
    assert step_date(date(2026, 1, 31), "every4months") == date(2026, 5, 31)
    # 6-month step: Jan -> Jul, and Nov -> next May (year wrap).
    assert step_date(date(2026, 1, 15), "every6months") == date(2026, 7, 15)
    assert step_date(date(2026, 11, 15), "every6months") == date(2027, 5, 15)


def test_cadence_labels_and_period_for_every_months() -> None:
    label, period = cadence_pair("every4months")
    assert label == "Every 4 months"
    assert period == pytest.approx(30.44 * 4)
    label, period = cadence_pair("every6months")
    assert label == "Every 6 months"
    assert period == pytest.approx(30.44 * 6)


def test_end_step_projections() -> None:
    # One-time never advances.
    assert end_step("once") == (0, 0)
    # Month-based steps are calendar months.
    assert end_step("monthly") == (1, 0)
    assert end_step("quarterly") == (3, 0)
    assert end_step("every4months") == (4, 0)
    assert end_step("every6months") == (6, 0)
    # Day/week and sub-month frequencies are fixed day counts.
    assert end_step("daily") == (0, 1)
    assert end_step("weekly") == (0, 7)
    assert end_step("biweekly") == (0, 14)
    assert end_step("semimonthly") == (0, 15)
    assert end_step("bimonthly") == (0, 61)  # 30.44 / 0.5, as step_date does


def test_step_date_day_and_week_units() -> None:
    assert step_date(date(2026, 1, 1), "daily", 2) == date(2026, 1, 3)
    assert step_date(date(2026, 1, 1), "weekly", 1) == date(2026, 1, 8)


def test_step_date_sub_month_day_count() -> None:
    # Twice a month falls back to a fixed day count (30.44 / 2 ≈ 15 days).
    assert step_date(date(2026, 1, 1), "semimonthly", 1) == date(2026, 1, 16)
    # Every other week = every 14 days.
    assert step_date(date(2026, 1, 5), "biweekly", 1) == date(2026, 1, 19)


def test_liveness_never_used() -> None:
    assert liveness(date(2026, 1, 1), None, None, None, None) == STATUS_NEVER


def test_liveness_active_fresh() -> None:
    asof = date(2026, 1, 1)
    assert liveness(asof, date(2025, 12, 15), None, None, 30.44) == STATUS_ACTIVE


def test_liveness_active_scheduled() -> None:
    asof = date(2026, 1, 1)
    assert liveness(asof, None, date(2026, 1, 15), None, 30.44) == STATUS_ACTIVE


def test_liveness_lapsed() -> None:
    asof = date(2026, 1, 1)
    # A long-stale posting with no future due date and no end date is lapsed,
    # provided it is not within the fresh window.
    old = date(2025, 5, 1)
    period = 5.0  # tiny period so old exceeds the fresh window quickly
    assert liveness(asof, old, None, None, period) == STATUS_LAPSED


def test_liveness_ended_not_fresh() -> None:
    asof = date(2026, 1, 1)
    assert (
        liveness(asof, date(2025, 6, 1), None, date(2025, 12, 1), 30.44) == STATUS_ENDED
    )


def test_liveness_ended_but_fresh_is_active() -> None:
    asof = date(2026, 1, 1)
    # End date passed but a very recent posting keeps it active (fresh wins).
    assert (
        liveness(asof, date(2025, 12, 20), None, date(2025, 12, 1), 30.44)
        == STATUS_ACTIVE
    )


def test_liveness_fresh_threshold_depends_on_period() -> None:
    asof = date(2026, 1, 1)
    recent = date(2025, 10, 1)  # 92 days before asof
    # With a 30-day period: 92 <= 2*30 + 45 -> fresh -> active.
    assert liveness(asof, recent, None, None, 30.44) == STATUS_ACTIVE
    # With a 1-day period the same 92-day gap is long stale -> lapsed.
    assert liveness(asof, recent, None, None, 1.0) == STATUS_LAPSED
    # Sanity: the freshness window formula.
    assert (asof - recent).days <= PERIODS_BEFORE_LAPSED * 30.44 + cadence.GRACE_DAYS
