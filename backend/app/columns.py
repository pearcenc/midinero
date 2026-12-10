"""Exact decimal column types (story #0302).

SQLite has five storage classes and none of them is a decimal. A column
declared ``NUMERIC`` gets *numeric affinity*: stored as ``INTEGER`` when the
value happens to be losslessly integral and as ``REAL`` — an IEEE-754 double —
otherwise. At this app's magnitudes that conversion survives a full-ledger sum
today, but ``docs/architecture.md`` § *Money rules* does not say "money must
come out right on the data we have"; it says a money column is never a
floating-point type, precisely so nobody has to re-measure the margin when a
scale changes or a derivation divides.

So money is stored as **minor units in an INTEGER column**, behind
:class:`ExactDecimal`. The alternative — exact digits as ``TEXT`` — is equally
exact and unusable: the `agent_reporting` surface (#0304) sums, window-sums,
orders and compares money *in SQL*, and text compares lexicographically, which
is wrong for negatives and for varying widths.

The scale is per column, not global. Money is scale 2; the non-money exact
decimals this app stores — interest rates, liveness budgets in seconds — keep
their own, and are never coerced to money's.

The conversion itself lives in :mod:`app.money` as a pure function. This module
is the thin SQLAlchemy binding over it.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import Dialect, Integer
from sqlalchemy.types import TypeDecorator

from app.money import (
    MONEY_SCALE,
    ExactDecimalError,
    from_minor_units,
    to_minor_units,
)


class ExactDecimal(TypeDecorator[Decimal]):
    """A ``Decimal`` of fixed scale, stored exactly as integer minor units."""

    impl = Integer
    cache_ok = True

    def __init__(self, scale: int) -> None:
        if scale < 0:
            raise ValueError("scale must not be negative")
        super().__init__()
        self.scale = scale

    def __repr__(self) -> str:
        return f"{type(self).__name__}(scale={self.scale})"

    @property
    def python_type(self) -> type[Decimal]:
        return Decimal

    def process_bind_param(self, value: Any, dialect: Dialect) -> int | None:
        """Decimal → minor units, refusing anything that cannot be exact.

        A ``float`` is refused at this boundary rather than converted. It is the
        one type the money rule exists to keep out of storage, and accepting it
        here would make the column's guarantee depend on whoever assigned it.
        """
        if value is None:
            return None
        if isinstance(value, bool | float):
            raise ExactDecimalError(
                f"{type(value).__name__} is not an exact decimal value; "
                "assign a Decimal (see app/money.py::to_decimal)"
            )
        if isinstance(value, int):
            value = Decimal(value)
        elif not isinstance(value, Decimal):
            raise ExactDecimalError(
                f"cannot store {type(value).__name__} in an exact decimal column"
            )
        return to_minor_units(value, self.scale)

    def process_result_value(self, value: Any, dialect: Dialect) -> Decimal | None:
        """Minor units → a ``Decimal`` carrying exactly this column's scale."""
        if value is None:
            return None
        return from_minor_units(int(value), self.scale)


class Money(ExactDecimal):
    """An amount of money: :data:`app.money.MONEY_SCALE` decimal places, exactly.

    Declared as its own type rather than ``ExactDecimal(2)`` at each column so
    "which columns are money" is a question the schema answers, which is what
    ``tests/test_money_columns.py`` reads back.
    """

    cache_ok = True

    def __init__(self) -> None:
        super().__init__(MONEY_SCALE)

    def __repr__(self) -> str:
        return "Money()"
