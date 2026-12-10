"""Unit + property tests for the pure HELOC derivations (feature #0175).

``app/heloc.py`` is a derivation module, so it is tested without a database and
to 100% line coverage: the sign convention, the zero floors, the missing/zero
credit-limit edges, the sentinel-date boundary, and the stale-snapshot rule.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from app.heloc import (
    LENDER_DATE_FLOOR,
    SNAPSHOT_STALE_AFTER_DAYS,
    account_credit,
    amount_owed,
    available_credit,
    is_snapshot_stale,
    normalize_lender_date,
    utilization,
)

# Money values spanning both signs at cent precision, the shape a HELOC balance
# actually takes (debt negative, overpayment positive).
_MONEY = st.decimals(
    min_value=Decimal("-1000000"),
    max_value=Decimal("1000000"),
    allow_nan=False,
    allow_infinity=False,
    places=2,
)
_POSITIVE_LIMIT = st.decimals(
    min_value=Decimal("0.01"),
    max_value=Decimal("1000000"),
    allow_nan=False,
    allow_infinity=False,
    places=2,
)


# ---- amount owed / account credit -------------------------------------------


def test_amount_owed_is_the_magnitude_of_a_debt_balance() -> None:
    """Debt is negative in the ledger; "Amount owed" is its positive twin."""
    assert amount_owed(Decimal("-42500.00")) == Decimal("42500.00")


def test_amount_owed_floors_a_zero_balance_at_zero() -> None:
    assert amount_owed(Decimal("0")) == Decimal("0.00")


def test_amount_owed_floors_an_account_credit_at_zero() -> None:
    """An overpaid facility owes nothing — never a negative "owed"."""
    assert amount_owed(Decimal("125.50")) == Decimal("0.00")


def test_account_credit_reports_an_overpayment_and_zero_otherwise() -> None:
    assert account_credit(Decimal("125.50")) == Decimal("125.50")
    assert account_credit(Decimal("0")) == Decimal("0.00")
    assert account_credit(Decimal("-42500.00")) == Decimal("0.00")


@given(balance=_MONEY)
def test_exactly_one_of_owed_and_credit_is_non_zero(balance: Decimal) -> None:
    """The two halves partition the signed balance: they never both apply."""
    owed = amount_owed(balance)
    credit = account_credit(balance)
    assert owed >= 0
    assert credit >= 0
    assert not (owed > 0 and credit > 0)
    # Together they reconstruct the signed balance exactly.
    assert credit - owed == balance


@given(balance=_MONEY)
def test_owed_and_credit_land_on_cents(balance: Decimal) -> None:
    assert amount_owed(balance).as_tuple().exponent == -2
    assert account_credit(balance).as_tuple().exponent == -2


# ---- available credit -------------------------------------------------------


def test_available_credit_is_limit_minus_amount_owed() -> None:
    assert available_credit(Decimal("100000"), Decimal("-42500.00")) == Decimal(
        "57500.00"
    )


def test_available_credit_is_absent_without_a_limit() -> None:
    """midinero never guesses a facility's line."""
    assert available_credit(None, Decimal("-42500.00")) is None


def test_available_credit_goes_negative_when_over_limit() -> None:
    """An over-drawn line reports the overage, not a reassuring zero."""
    assert available_credit(Decimal("10000"), Decimal("-12500.00")) == Decimal(
        "-2500.00"
    )


def test_available_credit_of_an_overpaid_facility_is_the_whole_limit() -> None:
    """``amount_owed`` is zero at a credit balance, so the full line is free —
    midinero does not add the overpayment on top of the line."""
    assert available_credit(Decimal("100000"), Decimal("250.00")) == Decimal(
        "100000.00"
    )


def test_available_credit_of_a_zero_limit_is_the_negated_debt() -> None:
    assert available_credit(Decimal("0"), Decimal("-500.00")) == Decimal("-500.00")


@given(limit=_POSITIVE_LIMIT, balance=_MONEY)
def test_available_credit_equals_limit_minus_owed(
    limit: Decimal, balance: Decimal
) -> None:
    assert available_credit(limit, balance) == (limit - amount_owed(balance)).quantize(
        Decimal("0.01")
    )


# ---- utilization ------------------------------------------------------------


def test_utilization_is_a_percentage_of_the_line() -> None:
    assert utilization(Decimal("100000"), Decimal("-42500.00")) == Decimal("42.500")


def test_utilization_rounds_to_three_decimal_places() -> None:
    assert utilization(Decimal("30000"), Decimal("-10000.00")) == Decimal("33.333")


def test_utilization_is_absent_without_a_limit() -> None:
    assert utilization(None, Decimal("-42500.00")) is None


def test_utilization_is_absent_at_a_zero_limit() -> None:
    """A zero line has no meaningful utilization — reported as unavailable
    rather than 0, 100, or an infinity."""
    assert utilization(Decimal("0"), Decimal("-500.00")) is None
    assert utilization(Decimal("0"), Decimal("0")) is None


def test_utilization_exceeds_one_hundred_when_over_limit() -> None:
    assert utilization(Decimal("10000"), Decimal("-12500.00")) == Decimal("125.000")


def test_utilization_is_zero_at_a_zero_balance_or_an_account_credit() -> None:
    assert utilization(Decimal("100000"), Decimal("0")) == Decimal("0.000")
    assert utilization(Decimal("100000"), Decimal("250.00")) == Decimal("0.000")


@given(limit=_POSITIVE_LIMIT, balance=_MONEY)
def test_utilization_is_never_negative(limit: Decimal, balance: Decimal) -> None:
    used = utilization(limit, balance)
    assert used is not None
    assert used >= 0


# ---- reconciling an import against the derivation ---------------------------


def test_available_credit_reconciles_with_the_exports_reported_magnitude() -> None:
    """Story #0177: the observed ``CREDITLINE`` export states *both* balances
    negatively — the ledger balance because debt is negative, and the available
    balance for the same reason, even though the lender's website shows a
    positive number. Availability is a positive quantity, so the export's
    magnitude must equal the derivation, with neither source's stored sign
    changed and availability never treated as cash.
    """
    ofx_ledger_balance = Decimal("-42500.00")
    ofx_available_balance = Decimal("-57500.00")
    credit_limit = Decimal("100000.00")

    assert abs(ofx_available_balance) == available_credit(
        credit_limit, ofx_ledger_balance
    )
    # And the stored balance keeps the sign the file carried.
    assert ofx_ledger_balance < 0
    assert amount_owed(ofx_ledger_balance) == abs(ofx_ledger_balance)


# ---- sentinel lender dates --------------------------------------------------


def test_sentinel_payoff_date_becomes_absent() -> None:
    """The observed ``01/01/1900`` payoff sentinel is not an obligation."""
    assert normalize_lender_date(date(1900, 1, 1)) is None


def test_missing_lender_date_stays_absent() -> None:
    assert normalize_lender_date(None) is None


def test_the_floor_itself_is_a_sentinel() -> None:
    assert normalize_lender_date(LENDER_DATE_FLOOR) is None


def test_a_date_after_the_floor_survives_unchanged() -> None:
    just_after = LENDER_DATE_FLOOR + timedelta(days=1)
    assert normalize_lender_date(just_after) == just_after
    assert normalize_lender_date(date(2026, 9, 15)) == date(2026, 9, 15)


@given(
    value=st.dates(min_value=date(1800, 1, 1), max_value=date(2200, 1, 1)),
)
def test_normalized_lender_dates_are_always_after_the_floor(value: date) -> None:
    normalized = normalize_lender_date(value)
    assert normalized is None or normalized > LENDER_DATE_FLOOR


# ---- snapshot staleness -----------------------------------------------------


def test_a_fresh_snapshot_is_not_stale() -> None:
    today = date(2026, 8, 29)
    assert is_snapshot_stale(today, today) is False
    assert is_snapshot_stale(today - timedelta(days=10), today) is False


def test_a_snapshot_exactly_at_the_boundary_is_not_yet_stale() -> None:
    today = date(2026, 8, 29)
    boundary = today - timedelta(days=SNAPSHOT_STALE_AFTER_DAYS)
    assert is_snapshot_stale(boundary, today) is False


def test_a_snapshot_one_day_past_the_boundary_is_stale() -> None:
    today = date(2026, 8, 29)
    past = today - timedelta(days=SNAPSHOT_STALE_AFTER_DAYS + 1)
    assert is_snapshot_stale(past, today) is True


def test_a_missing_snapshot_is_absent_rather_than_stale() -> None:
    assert is_snapshot_stale(None, date(2026, 8, 29)) is False


def test_a_future_dated_snapshot_is_not_stale() -> None:
    today = date(2026, 8, 29)
    assert is_snapshot_stale(today + timedelta(days=5), today) is False
