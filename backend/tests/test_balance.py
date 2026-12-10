"""Tests for app.balance — the running-balance derivation (100% coverage)."""

from __future__ import annotations

from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from app.balance import attach_balances, running_balances

amounts = st.lists(
    st.decimals(min_value=Decimal("-1_000_000"), max_value=Decimal("1_000_000")),
    max_size=200,
)
start = st.decimals(
    min_value=Decimal("-1_000_000_000"), max_value=Decimal("1_000_000_000")
)


class _Row:
    """A minimal value object exposing an ``amount`` (for attach_balances)."""

    def __init__(self, amount: Decimal) -> None:
        self.amount = amount


# ---- running_balances -------------------------------------------------------


def test_running_balances_empty() -> None:
    assert running_balances([], Decimal("100")) == []


def test_running_balances_single_step() -> None:
    assert running_balances([Decimal("10.50")], Decimal("5.00")) == [Decimal("15.50")]


def test_running_balances_accumulates_with_negative() -> None:
    assert running_balances(
        [Decimal("100"), Decimal("-30"), Decimal("20")], Decimal("0")
    ) == [Decimal("100"), Decimal("70"), Decimal("90")]


@given(amounts, start)
@settings(max_examples=200)
def test_running_balances_each_step_moves_by_row_amount(amounts, start) -> None:
    result = running_balances(amounts, start)
    assert len(result) == len(amounts)
    for i, amount in enumerate(amounts):
        before = start if i == 0 else result[i - 1]
        assert result[i] == before + amount


@given(amounts, start)
@settings(max_examples=200)
def test_running_balances_last_equals_start_plus_total(amounts, start) -> None:
    result = running_balances(amounts, start)
    total = start
    for amount in amounts:
        total = total + amount
    if result:
        assert result[-1] == total


# ---- attach_balances --------------------------------------------------------


def test_attach_balances_composes_over_rows() -> None:
    rows = [_Row(Decimal("10")), _Row(Decimal("-4")), _Row(Decimal("7"))]
    assert attach_balances(rows, Decimal("0")) == [
        Decimal("10"),
        Decimal("6"),
        Decimal("13"),
    ]
