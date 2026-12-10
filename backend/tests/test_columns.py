"""Exact decimal columns on a database with no decimal type (story #0302).

The measurement that motivated this is in the issue: 9,303 rows of two-decimal
amounts summed through a ``NUMERIC`` column on SQLite came back exactly right,
because a double carries ~15–16 significant digits and these values need ~9. The
point of these tests is that the guarantee no longer rests on that margin — the
column is an INTEGER of minor units, so exactness is a property of the type
rather than of the data anyone has looked at.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st
from sqlalchemy import Column, MetaData, Table, create_engine, func, select
from sqlalchemy.exc import StatementError

from app.columns import ExactDecimal, Money
from app.money import ExactDecimalError, decimal_str, money_str

# Scales this app actually stores, so the non-money cases are the real ones:
# interest rates and Numeric(10, 3) liveness budgets in seconds; 4 and 6 are
# kept as wider cases.
NON_MONEY_SCALES = [3, 4, 6]


def _engine_with(column_type: Any) -> tuple[object, Table]:
    """An in-memory SQLite database holding one column of *column_type*."""
    metadata = MetaData()
    table = Table("amounts", metadata, Column("value", column_type))
    engine = create_engine("sqlite://")
    metadata.create_all(engine)
    return engine, table


# ---- the storage class is the whole point -----------------------------------


def test_a_money_column_is_an_integer_not_a_real() -> None:
    """The rule is about the type, not about today's magnitudes."""
    engine, table = _engine_with(Money())
    with engine.begin() as connection:  # type: ignore[attr-defined]
        connection.execute(table.insert(), [{"value": Decimal("-1234.56")}])
        declared = connection.exec_driver_sql(
            "SELECT type FROM pragma_table_info('amounts') WHERE name = 'value'"
        ).scalar_one()
        stored = connection.exec_driver_sql(
            "SELECT typeof(value) FROM amounts"
        ).scalar_one()
    assert declared == "INTEGER"
    assert stored == "integer"


def test_the_stored_value_is_minor_units() -> None:
    engine, table = _engine_with(Money())
    with engine.begin() as connection:  # type: ignore[attr-defined]
        connection.execute(table.insert(), [{"value": Decimal("-1234.56")}])
        assert connection.exec_driver_sql("SELECT value FROM amounts").scalar_one() == (
            -123456
        )


def test_sql_sums_money_exactly_and_reconciles_with_python() -> None:
    """The reason TEXT was not a candidate: #0304 aggregates money in SQL."""
    amounts = [Decimal("0.01"), Decimal("-326945.42"), Decimal("19.99"), Decimal("0")]
    engine, table = _engine_with(Money())
    with engine.begin() as connection:  # type: ignore[attr-defined]
        connection.execute(table.insert(), [{"value": value} for value in amounts])
        in_sql = connection.execute(select(func.sum(table.c.value))).scalar_one()
    assert in_sql == sum(amounts)
    assert money_str(in_sql) == "-326925.42"


def test_sql_orders_and_compares_money_correctly_across_signs() -> None:
    """Where a TEXT representation would have sorted lexicographically."""
    amounts = [Decimal("-9.00"), Decimal("100.00"), Decimal("-100.00"), Decimal("9.00")]
    engine, table = _engine_with(Money())
    with engine.begin() as connection:  # type: ignore[attr-defined]
        connection.execute(table.insert(), [{"value": value} for value in amounts])
        ordered = list(
            connection.execute(select(table.c.value).order_by(table.c.value)).scalars()
        )
        negatives = list(
            connection.execute(
                select(table.c.value).where(table.c.value < Decimal("0"))
            ).scalars()
        )
    assert ordered == sorted(amounts)
    assert sorted(negatives) == [Decimal("-100.00"), Decimal("-9.00")]


def test_null_survives_in_both_directions() -> None:
    engine, table = _engine_with(Money())
    with engine.begin() as connection:  # type: ignore[attr-defined]
        connection.execute(table.insert(), [{"value": None}])
        assert connection.execute(select(table.c.value)).scalar_one() is None


# ---- scale is per column ----------------------------------------------------


@pytest.mark.parametrize("scale", NON_MONEY_SCALES)
def test_a_non_money_decimal_keeps_its_own_scale(scale: int) -> None:
    """Nothing is coerced to money's two places."""
    value = Decimal(1).scaleb(-scale)  # the smallest step this column can hold
    engine, table = _engine_with(ExactDecimal(scale))
    with engine.begin() as connection:  # type: ignore[attr-defined]
        connection.execute(table.insert(), [{"value": value}])
        stored = connection.exec_driver_sql("SELECT value FROM amounts").scalar_one()
        read_back = connection.execute(select(table.c.value)).scalar_one()
    assert stored == 1
    assert read_back == value
    assert decimal_str(read_back) == f"0.{'0' * (scale - 1)}1"


def test_a_confidence_is_not_rounded_to_cents() -> None:
    """The concrete regression: Numeric(5, 4) through a money-scaled column."""
    engine, table = _engine_with(ExactDecimal(4))
    with engine.begin() as connection:  # type: ignore[attr-defined]
        connection.execute(table.insert(), [{"value": Decimal("0.8125")}])
        assert connection.execute(select(table.c.value)).scalar_one() == Decimal(
            "0.8125"
        )


def test_a_negative_scale_is_refused() -> None:
    with pytest.raises(ValueError, match="scale must not be negative"):
        ExactDecimal(-1)


# ---- what cannot be stored raises rather than rounding ----------------------


def test_a_value_finer_than_the_scale_raises() -> None:
    """Rounding into storage is how a total stops reconciling with its rows.

    SQLAlchemy wraps a bind-time failure in ``StatementError``; what matters is
    that the write does not happen and the cause names the scale.
    """
    engine, table = _engine_with(Money())
    with (
        engine.begin() as connection,  # type: ignore[attr-defined]
        pytest.raises(StatementError) as excinfo,
    ):
        connection.execute(table.insert(), [{"value": Decimal("1.005")}])
    assert isinstance(excinfo.value.orig, ExactDecimalError)
    assert "more than 2 decimal places" in str(excinfo.value.orig)


@pytest.mark.parametrize("value", [1.0, True, "1.00", None.__class__])
def test_only_an_exact_value_may_be_bound(value: object) -> None:
    """A float is the one type the rule exists to keep out of storage."""
    money = Money()
    with pytest.raises(ExactDecimalError):
        money.process_bind_param(value, None)  # type: ignore[arg-type]


def test_trailing_zeros_past_the_scale_are_not_a_loss() -> None:
    """``Decimal("1.500")`` is representable at scale 2; only digits are.

    An importer that produces a three-place zero is not a bug, so the check is
    on the remainder rather than on the exponent.
    """
    assert Money().process_bind_param(Decimal("1.500"), None) == 150  # type: ignore[arg-type]


def test_an_int_is_an_exact_decimal() -> None:
    assert Money().process_bind_param(5, None) == 500  # type: ignore[arg-type]


def test_a_non_finite_decimal_is_refused() -> None:
    with pytest.raises(ExactDecimalError, match="not a finite decimal"):
        Money().process_bind_param(Decimal("NaN"), None)  # type: ignore[arg-type]


def test_the_types_describe_themselves() -> None:
    assert repr(Money()) == "Money()"
    assert repr(ExactDecimal(6)) == "ExactDecimal(scale=6)"
    assert Money().python_type is Decimal


# ---- the property, not the examples -----------------------------------------

MONEY_AMOUNTS = st.decimals(
    min_value=Decimal("-1e12"),
    max_value=Decimal("1e12"),
    places=2,
    allow_nan=False,
    allow_infinity=False,
)


@given(MONEY_AMOUNTS)
@hypothesis_settings(max_examples=200)
def test_money_round_trips_exactly(amount: Decimal) -> None:
    """Equality, not approximate equality — including zero and the negatives
    the signed-debt convention makes ordinary here."""
    money = Money()
    stored = money.process_bind_param(amount, None)  # type: ignore[arg-type]
    assert isinstance(stored, int)
    read_back = money.process_result_value(stored, None)  # type: ignore[arg-type]
    assert read_back == amount
    # And the string the API emits is the documented one, for every amount.
    assert money_str(read_back) == money_str(amount)
    assert read_back is not None
    assert -read_back.as_tuple().exponent == 2  # type: ignore[operator]


@given(st.integers(min_value=0, max_value=8), st.integers(-(10**15), 10**15))
def test_any_scale_round_trips_exactly(scale: int, minor: int) -> None:
    column = ExactDecimal(scale)
    value = column.process_result_value(minor, None)  # type: ignore[arg-type]
    assert column.process_bind_param(value, None) == minor  # type: ignore[arg-type]


def test_a_magnitude_past_the_decimal_context_is_still_exact() -> None:
    """``scaleb``/``*`` round at the context's 28 digits; the digit tuple does not."""
    huge = Decimal("123456789012345678901234567890.99")
    money = Money()
    stored = money.process_bind_param(huge, None)  # type: ignore[arg-type]
    assert stored == 12345678901234567890123456789099
    assert money.process_result_value(stored, None) == huge  # type: ignore[arg-type]
