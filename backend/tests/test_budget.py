"""Pure Budget facts, calendar projection and cent reconciliation (#0366)."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.budget import Actual, PlanItem, derive_budget, reference_window, totals
from app.forecast import Series
from app.money import from_minor_units, round_money

TODAY = date(2026, 1, 1)


def plan(item_id: int = 1, label: int | None = 1, **kwargs) -> PlanItem:
    return PlanItem(
        Series(
            **(
                {
                    "item_id": item_id,
                    "kind": "bill",
                    "amount": Decimal("100.00"),
                    "frequency": "monthly",
                    "payee": "Synthetic",
                    "account_id": 1,
                    "account_name": "Checking",
                    "seed_date": TODAY,
                }
                | kwargs
            )
        ),
        label,
    )


def test_reference_window_is_twelve_calendar_months_including_leap_days() -> None:
    assert reference_window(date(2024, 1, 1)) == (date(2024, 1, 1), date(2024, 12, 31))
    assert reference_window(date(2024, 2, 29)) == (date(2024, 2, 29), date(2025, 2, 27))


def test_plan_and_actual_directions_labels_and_refunds() -> None:
    items = [plan(), plan(2, None, kind="deposit", amount=Decimal("2000.00"))]
    entries = [
        Actual(TODAY, Decimal("-120.00"), "manual", 1),
        Actual(TODAY, Decimal("20.00"), "manual", 1),
        Actual(TODAY, Decimal("2000.00"), "deposit", None),
        Actual(TODAY, Decimal("-5.00"), "withdrawal", None),
        Actual(TODAY, Decimal("-7.00"), "withdrawal", 3),
        Actual(TODAY, Decimal("-900.00"), "transfer", 1),
        Actual(TODAY, Decimal("0.00"), "manual", None),
        Actual(TODAY - timedelta(days=1), Decimal("-999"), "manual", 1),
        Actual(date(2027, 1, 1), Decimal("999"), "manual", 1),
    ]
    rows, exceptions = derive_budget(TODAY, TODAY, date(2026, 12, 31), items, entries)
    by_key = {(r.direction, r.label_id): r for r in rows}
    assert by_key["outflow", 1].planned == Decimal("1200.00")
    assert by_key["outflow", 1].actual == Decimal("120.00")
    assert by_key["outflow", 1].variance == Decimal("-1080.00")
    assert by_key["inflow", 1].actual == Decimal("20.00")
    assert by_key["inflow", None].planned == Decimal("24000.00")
    assert by_key["outflow", 3].actual_count == 1
    assert by_key["outflow", None].actual == Decimal("5.00")
    assert totals(rows, "outflow").actual == Decimal("132.00")
    assert totals(rows, "outflow").variance == Decimal("-1068.00")
    assert not exceptions


def test_exceptions_clamps_overrides_and_exhaustion() -> None:
    items = [
        plan(
            seed_date=date(2026, 1, 31),
            anchor_day=31,
            remaining_count=4,
            overrides={date(2026, 3, 31): Decimal("77.77")},
        ),
        plan(2, None, frequency="once", amount=Decimal("9.99")),
        plan(3, 3, remaining_count=2, seed_date=date(2025, 12, 1)),
        plan(4, 4, remaining_count=0, seed_date=None),
        plan(5, 5, frequency="once", seed_date=date(2028, 1, 1)),
    ]
    rows, exceptions = derive_budget(TODAY, TODAY, date(2026, 12, 31), items, [])
    assert next(
        row for row in rows if row.direction == "outflow" and row.label_id == 1
    ).reference_amount == Decimal("377.77")
    assert exceptions[0].reference_occurrences == 4
    assert exceptions[1].reasons == ("one_time",)
    assert exceptions[2].reasons == ("finite_series", "overdue_pending")
    assert exceptions[2].reference_occurrences == 1
    assert exceptions[3].reference_occurrences == 0
    assert exceptions[4].reference_amount == 0


def test_partial_periods_allocate_rounding_residual_deterministically() -> None:
    items = [
        plan(1, 1, frequency="yearly", amount=Decimal("0.01")),
        plan(2, 2, frequency="yearly", amount=Decimal("0.01")),
    ]
    rows, _ = derive_budget(TODAY, TODAY, TODAY + timedelta(days=182), items, [])
    outflows = {r.label_id: r.planned for r in rows if r.direction == "outflow"}
    assert outflows == {None: Decimal("0.00"), 1: Decimal("0.01"), 2: Decimal("0.00")}


def test_invalid_period_or_plan_kind_is_rejected() -> None:
    with pytest.raises(ValueError, match="before start"):
        derive_budget(TODAY, TODAY, TODAY - timedelta(days=1), [], [])
    with pytest.raises(ValueError, match="only bills and deposits"):
        derive_budget(TODAY, TODAY, TODAY, [plan(kind="transfer")], [])


def test_empty_budget_has_explicit_unlabelled_rows() -> None:
    rows, exceptions = derive_budget(TODAY, TODAY, TODAY, [], [])
    assert [(row.direction, row.label_id, row.actual, row.planned) for row in rows] == [
        ("outflow", None, Decimal("0.00"), Decimal("0.00")),
        ("inflow", None, Decimal("0.00"), Decimal("0.00")),
    ]
    assert not exceptions


@given(cents=st.lists(st.integers(0, 100000), max_size=15), days=st.integers(1, 3000))
def test_scaled_category_totals_reconcile_to_the_rounded_household_plan(
    cents: list[int], days: int
) -> None:
    items = [
        plan(
            index + 1, index + 1, frequency="yearly", amount=from_minor_units(value, 2)
        )
        for index, value in enumerate(cents)
    ]
    rows, _ = derive_budget(TODAY, TODAY, TODAY + timedelta(days=days - 1), items, [])
    total = sum(row.planned for row in rows if row.direction == "outflow")
    expected = round_money(
        from_minor_units(sum(cents), 2) * Decimal(days) / Decimal(365)
    )
    assert total == expected
    reversed_rows, _ = derive_budget(
        TODAY, TODAY, TODAY + timedelta(days=days - 1), list(reversed(items)), []
    )
    assert rows == reversed_rows


@pytest.mark.parametrize("kind,direction", [("bill", "outflow"), ("deposit", "inflow")])
def test_one_time_occurrences_keep_their_overridden_dated_amount_out_of_the_rate(
    kind, direction
) -> None:
    due = date(2026, 2, 28)
    items = [
        plan(
            frequency="once",
            kind=kind,
            seed_date=due,
            remaining_count=1,
            overrides={due: Decimal("123.45")},
        )
    ]
    rows, exceptions = derive_budget(TODAY, TODAY, date(2027, 12, 31), items, [])
    assert totals(rows, direction).planned == 0
    assert exceptions[0].due_date == due
    assert exceptions[0].one_time_amount == Decimal("123.45")
    assert exceptions[0].reference_amount == Decimal("123.45")


def test_one_time_outside_reference_or_without_pending_date_does_not_become_a_lump_sum() -> (
    None
):
    items = [
        plan(frequency="once", seed_date=date(2028, 1, 1)),
        plan(2, 2, frequency="once", seed_date=None),
        plan(3, 3, frequency="once", remaining_count=0),
    ]
    rows, exceptions = derive_budget(TODAY, TODAY, date(2028, 12, 31), items, [])
    assert totals(rows, "outflow").planned == 0
    assert all(item.one_time_amount is None for item in exceptions)
