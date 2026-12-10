"""Pure, aggressively-tested money helpers.

Midinero's core doctrine (see ``docs/testing.md``): **derivations are pure
functions of their inputs** — no I/O, no global state, no mutation — and they
are unit-tested to 100% line coverage. This module is the seed of that
doctrine and models what every future derivation function (liveness, typical
cost, pending-vs-committed) must look like.

Money is always handled as ``Decimal`` with monetary precision (2 decimal
places). **Never use binary floats for money** — not in Python and not in
storage. :func:`to_minor_units` and :func:`from_minor_units` are the exact,
context-independent conversion this app stores money through; the column type
that uses them is :class:`app.columns.Money` (story #0302).
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

__all__ = [
    "CENTS",
    "MONEY_SCALE",
    "ExactDecimalError",
    "MoneyValueError",
    "to_minor_units",
    "from_minor_units",
    "to_decimal",
    "round_money",
    "money_str",
    "decimal_str",
    "rate_str",
    "negate",
    "percent_share",
    "percent_change",
    "infer_opening_balance",
]

# One cent — the quantum of monetary arithmetic.
CENTS = Decimal("0.01")

# Money's scale: two decimal places, by convention and by every source this app
# imports from. Non-money exact decimals (rates, prices, budgets, confidences)
# keep their own scales and are never coerced to this one.
MONEY_SCALE = 2

# Rounding precision for derived percentages (3 decimal places).
_PERCENT_QUANTUM = Decimal("0.001")

# Result for undefined divisions (total/old of zero).
_UNDEFINED = Decimal("NaN")


class MoneyValueError(ValueError):
    """Raised when a value cannot be interpreted as money."""


class ExactDecimalError(ValueError):
    """A value cannot be stored exactly at a column's scale (story #0302)."""


def to_minor_units(value: Decimal, scale: int) -> int:
    """Exact minor units of *value* at *scale*, or raise.

    The storage direction of this app's decimal representation: a value is kept
    as the integer ``value * 10**scale``, which SQL can sum, order and index
    exactly on a database with no decimal type at all.

    It **raises rather than rounds**. A value finer than the column's scale —
    a ``Decimal("1.005")`` reaching a money column — is a bug upstream, and
    quietly rounding it into storage is how a money total stops reconciling with
    its own rows.

    Done on the digit tuple rather than with ``Decimal`` arithmetic, so the
    answer does not depend on the caller's decimal context: ``scaleb`` and
    ``*`` both round at the context's precision, which for a large enough
    amount would put an inexact value in the "exact" path.
    """
    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):  # NaN, sNaN, Infinity
        raise ExactDecimalError(f"{value} is not a finite decimal")
    unscaled = int("".join(str(digit) for digit in digits))
    shift = exponent + scale
    minor: int
    if shift >= 0:
        # int ** non-negative int is an int; typeshed widens it, so pin it here.
        minor = unscaled * int(10**shift)
    else:
        minor, remainder = divmod(unscaled, int(10 ** (-shift)))
        if remainder:
            raise ExactDecimalError(
                f"{value} needs more than {scale} decimal place"
                f"{'' if scale == 1 else 's'} and cannot be stored exactly"
            )
    return -minor if sign else minor


def from_minor_units(minor: int, scale: int) -> Decimal:
    """The exact ``Decimal`` *minor* units represent at *scale*.

    Always carries exactly *scale* decimal places, which is what makes the
    serialized form stable: ``100000`` comes back as ``Decimal("100000.00")``
    rather than the ``Decimal("1.0E+5")`` a ``NUMERIC`` column round-tripped.
    Built from the digit tuple for the same context-independence as above.
    """
    sign = 1 if minor < 0 else 0
    digits = tuple(int(character) for character in str(abs(minor)))
    return Decimal((sign, digits, -scale))


def to_decimal(value: object) -> Decimal:
    """Coerce *value* to a monetary ``Decimal`` without float surprise.

    Floats are converted through their shortest string representation so that
    ``0.1`` becomes exactly ``Decimal("0.1")`` rather than a noisy binary
    expansion. ``bool`` is deliberately rejected (``True == 1`` is never money).
    """
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise MoneyValueError("bool is not a money value")
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        try:
            return Decimal(value)
        except InvalidOperation as exc:
            raise MoneyValueError(f"{value!r} is not a decimal") from exc
    raise MoneyValueError(f"cannot coerce {type(value).__name__} to Decimal")


def round_money(value: Decimal, rounding: str = ROUND_HALF_UP) -> Decimal:
    """Round *value* to the nearest cent (2 decimal places)."""
    return value.quantize(CENTS, rounding=rounding)


def decimal_str(value: Decimal) -> str:
    """Plain-decimal text for *value*, preserving its precision.

    ``str(Decimal)`` switches to scientific notation for values with a positive
    exponent — a ``NUMERIC`` column round-trips ``100000`` as ``Decimal("1.0E+5")``,
    which would leave ``"1.0E+5"`` in the JSON API. The ``f`` format never does.
    Use this for non-money exact decimals (e.g. an interest rate), where the
    stored precision is meaningful and must not be quantized away.
    """
    return f"{value:f}"


def rate_str(value: Decimal) -> str:
    """Plain-decimal text for an exact non-money decimal, without padding.

    A rate is stored at a *declared* scale now (#0302/#0303), so a rate entered
    as ``7.375`` reads back as ``Decimal("7.375000")`` and
    :func:`decimal_str` would put ``"7.375000"`` in the API and, from there,
    ``7.375000%`` on the screen. The stored scale is a storage decision and
    trailing zeros past the entered value carry no information, so they are
    trimmed — while the digits that do are kept exactly.

    Money never goes through here: its two places are the documented contract,
    and ``0.00`` must not become ``0``.
    """
    trimmed = value.normalize()
    # ``normalize`` turns 100 into 1E+2; re-expand rather than emit an exponent.
    if trimmed == trimmed.to_integral_value():
        trimmed = trimmed.quantize(Decimal(1))
    return decimal_str(trimmed)


def money_str(value: Decimal) -> str:
    """Plain-decimal, cent-precision text for a money value.

    The serialization counterpart of :func:`round_money`: every money string the
    API emits through this helper has exactly two decimal places and never uses
    scientific notation, so a genuine zero reads ``"0.00"`` rather than ``"0E-8"``.
    """
    return decimal_str(round_money(value))


def negate(value: Decimal) -> Decimal:
    """Return the additive inverse of *value* (sign flipped)."""
    return -value


def percent_share(part: Decimal, total: Decimal) -> Decimal:
    """The percentage *part* is of *total*, rounded to 3 decimal places.

    Returns ``NaN`` when *total* is zero so an undefined division can never
    silently mislead; callers decide how to present it.
    """
    if total == 0:
        return _UNDEFINED
    return (part / total * Decimal("100")).quantize(
        _PERCENT_QUANTUM, rounding=ROUND_HALF_UP
    )


def percent_change(old: Decimal, new: Decimal) -> Decimal:
    """Percent change from *old* to *new*: ``(new - old) / old * 100``.

    Returns ``NaN`` when *old* is zero.
    """
    if old == 0:
        return _UNDEFINED
    return ((new - old) / old * Decimal("100")).quantize(
        _PERCENT_QUANTUM, rounding=ROUND_HALF_UP
    )


def infer_opening_balance(
    ledger_balance: Decimal, sum_transactions: Decimal
) -> Decimal:
    """Infer a client-side opening balance from a statement's closing balance.

    ``opening = ledger_balance - sum_transactions``: the balance a financed
    account had immediately before its first stored transaction. Used on first
    import to anchor an account seeded with only a window of recent history.
    """
    return ledger_balance - sum_transactions
