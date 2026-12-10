"""Tests for app.money — the seed derivation module (targeted 100% coverage).

Establishes the doctrine from docs/testing.md: derivations are pure functions,
and calculations are verified with property tests (hypothesis) plus concrete
edge cases so the module reaches full line (and branch) coverage.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app import money
from app.money import (
    CENTS,
    MoneyValueError,
    decimal_str,
    infer_opening_balance,
    money_str,
    negate,
    percent_change,
    percent_share,
    round_money,
    to_decimal,
)

# A strategy of finite Decimals within a reasonable money magnitude.
decimals = st.decimals(
    min_value=Decimal("-1_000_000_000"),
    max_value=Decimal("1_000_000_000"),
    allow_nan=False,
    allow_infinity=False,
)


# ---- to_decimal -------------------------------------------------------------


@given(decimals)
def test_to_decimal_identity_for_decimal(value: Decimal) -> None:
    assert to_decimal(value) == value


@given(
    st.floats(
        min_value=-1_000_000.0,
        max_value=1_000_000.0,
        allow_nan=False,
        allow_infinity=False,
    )
)
def test_to_decimal_from_float_is_exact(f: float) -> None:
    # Float→Decimal goes through the shortest string representation, so the
    # result must equal Decimal(str(f)) exactly — no binary noise.
    assert to_decimal(f) == Decimal(str(f))


@given(st.integers(min_value=-(2**40), max_value=2**40))
def test_to_decimal_from_int(i: int) -> None:
    assert to_decimal(i) == Decimal(i)


@given(st.decimals(min_value=Decimal("-1e6"), max_value=Decimal("1e6")))
def test_to_decimal_from_str_roundtrips(value: Decimal) -> None:
    assert to_decimal(str(value)) == value


def test_to_decimal_from_str_rejects_non_numeric() -> None:
    with pytest.raises(MoneyValueError):
        to_decimal("not-a-number")


def test_to_decimal_rejects_bool() -> None:
    with pytest.raises(MoneyValueError):
        to_decimal(True)  # type: ignore[arg-type]  # deliberate misuse test
    with pytest.raises(MoneyValueError):
        to_decimal(False)  # type: ignore[arg-type]


def test_to_decimal_rejects_unsupported_type() -> None:
    with pytest.raises(MoneyValueError):
        to_decimal(object())  # type: ignore[arg-type]


# ---- round_money ------------------------------------------------------------


@given(decimals)
@settings(max_examples=200)
def test_round_money_lands_on_cents(value: Decimal) -> None:
    rounded = round_money(value)
    assert rounded == rounded.quantize(CENTS)
    # Half-up rounding must never move the value by more than half a cent.
    assert abs(value - rounded) <= Decimal("0.005")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("1.005"), Decimal("1.01")),  # half-up
        (Decimal("-1.005"), Decimal("-1.01")),  # half-up away from zero
        (Decimal("1.004"), Decimal("1.00")),
        (Decimal("123.456"), Decimal("123.46")),
    ],
)
def test_round_money_cases(value: Decimal, expected: Decimal) -> None:
    assert round_money(value) == expected


# ---- negate -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [(Decimal("12.34"), Decimal("-12.34")), (Decimal("-5.00"), Decimal("5.00"))],
)
def test_negate(value: Decimal, expected: Decimal) -> None:
    assert negate(value) == expected


# ---- percent_share ----------------------------------------------------------


def test_percent_share_quarter() -> None:
    assert percent_share(Decimal("25"), Decimal("100")) == Decimal("25.000")


def test_percent_share_rounding() -> None:
    assert percent_share(Decimal("1"), Decimal("3")) == Decimal("33.333")


def test_percent_share_zero_total_is_undefined() -> None:
    result = percent_share(Decimal("5"), Decimal("0"))
    assert result.is_nan()


# ---- percent_change ---------------------------------------------------------


def test_percent_change_doubling() -> None:
    assert percent_change(Decimal("100"), Decimal("200")) == Decimal("100.000")


def test_percent_change_decrease() -> None:
    assert percent_change(Decimal("100"), Decimal("75")) == Decimal("-25.000")


def test_percent_change_zero_old_is_undefined() -> None:
    result = percent_change(Decimal("0"), Decimal("10"))
    assert result.is_nan()


# ---- infer_opening_balance --------------------------------------------------


def test_infer_opening_balance_bank() -> None:
    assert infer_opening_balance(Decimal("8276.74"), Decimal("2013.52")) == Decimal(
        "6263.22"
    )


def test_infer_opening_balance_credit_negative() -> None:
    assert infer_opening_balance(Decimal("1234.56"), Decimal("-452.66")) == Decimal(
        "1687.22"
    )


def test_infer_opening_balance_zero_period() -> None:
    assert infer_opening_balance(Decimal("5000.00"), Decimal("0")) == Decimal("5000.00")


# ---- plain-decimal serialization --------------------------------------------


def test_decimal_str_never_uses_scientific_notation() -> None:
    """A ``NUMERIC`` column round-trips 100000 as ``Decimal("1.0E+5")``; the API
    must not put ``"1.0E+5"`` on the wire."""
    assert decimal_str(Decimal("1.0E+5")) == "100000"
    assert decimal_str(Decimal("1E-3")) == "0.001"


def test_decimal_str_preserves_precision() -> None:
    """A rate's stored precision is meaningful and must not be quantized away."""
    assert decimal_str(Decimal("7.375")) == "7.375"
    assert decimal_str(Decimal("0")) == "0"


def test_money_str_is_cent_precision_and_plain() -> None:
    assert money_str(Decimal("1.0E+5")) == "100000.00"
    assert money_str(Decimal("412.18")) == "412.18"
    assert money_str(Decimal("-42500")) == "-42500.00"


def test_money_str_renders_a_genuine_zero_as_zero() -> None:
    assert money_str(Decimal("0")) == "0.00"
    assert money_str(Decimal("0E-8")) == "0.00"


@given(value=decimals)
def test_money_str_always_has_two_decimal_places(value: Decimal) -> None:
    text = money_str(value)
    assert "E" not in text and "e" not in text
    assert len(text.split(".")[1]) == 2
    assert Decimal(text) == round_money(value)


@given(value=decimals)
def test_decimal_str_round_trips_exactly(value: Decimal) -> None:
    assert Decimal(decimal_str(value)) == value


# ---- boundary / sanity on the whole module surface --------------------------


def test_module_exports_round_trip() -> None:
    # Ensure every public helper is present (guards against accidental renames).
    for name in money.__all__:
        assert hasattr(money, name)


# ---- rate_str: an exact non-money decimal, without its column's padding ------


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (Decimal("7.375000"), "7.375"),
        (Decimal("7.500000"), "7.5"),
        (Decimal("0.000000"), "0"),
        (Decimal("100.000000"), "100"),
        (Decimal("6.250000"), "6.25"),
        (Decimal("0.000001"), "0.000001"),
    ],
)
def test_a_rate_drops_the_zeros_its_scale_added(stored: Decimal, expected: str) -> None:
    """A rate is stored at a declared scale (#0303), so it reads back padded.

    The padding is a storage decision and carries no information; ``100`` is the
    case that matters, because ``Decimal.normalize`` turns it into ``1E+2``.
    """
    assert money.rate_str(stored) == expected


def test_money_is_never_trimmed_that_way() -> None:
    """Two places is money's documented contract; 0.00 must not become 0."""
    assert money.money_str(Decimal("0.00")) == "0.00"
    assert money.money_str(Decimal("100")) == "100.00"
