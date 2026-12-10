"""DB-free tests for app.schemas — money-as-string contract and cursor keyset."""

from __future__ import annotations

from datetime import date

import pytest

from app.schemas import (
    AccountCreate,
    AccountOut,
    AccountUpdate,
    HelocSnapshotIn,
    HelocSnapshotSubmit,
    LedgerEntryOut,
    decode_cursor,
    encode_cursor,
)

# ---- cursor helpers ---------------------------------------------------------


def test_cursor_roundtrip() -> None:
    cursor = encode_cursor(date(2026, 8, 14), 42)
    assert cursor == "2026-08-14:42"
    assert decode_cursor(cursor) == (date(2026, 8, 14), 42)


def test_cursor_none_yields_none() -> None:
    assert decode_cursor(None) is None
    assert decode_cursor("") is None


def test_cursor_invalid_yields_none() -> None:
    assert decode_cursor("not-a-cursor") is None
    assert decode_cursor("2026-13-99:abc") is None
    # A multi-':' payload must degrade to None rather than raise.
    assert decode_cursor("2026-08-14:1:2") is None


# ---- response shapes --------------------------------------------------------


def test_account_out_serializes_balance_as_string() -> None:
    out = AccountOut(
        id=1,
        name="Bank",
        kind="checking",
        institution_name=None,
        opening_balance="500.00",
        current_balance="12.34",
    )
    assert out.model_dump()["current_balance"] == "12.34"
    assert out.model_dump()["opening_balance"] == "500.00"


def test_account_out_opening_balance_defaults_to_zero() -> None:
    out = AccountOut(id=1, name="Bank", kind="checking", institution_name=None)
    assert out.model_dump()["opening_balance"] == "0"


def test_account_out_includes_statement_cycle_fields() -> None:
    out = AccountOut(
        id=1,
        name="Card",
        kind="credit",
        institution_name=None,
        statement_close_day=26,
        payment_due_day=24,
        statement_balance="-1000.00",
        statement_balance_asof=date(2026, 8, 17),
    )
    data = out.model_dump()
    assert data["statement_close_day"] == 26
    assert data["payment_due_day"] == 24
    assert data["statement_balance"] == "-1000.00"
    assert data["statement_balance_asof"] == date(2026, 8, 17)


def test_account_cycle_days_bounded_1_to_31() -> None:
    """AC.1 — non-null cycle days must be in 1..31 (0/32 are rejected)."""
    from app.schemas import AccountCreate

    # Boundary values are accepted.
    AccountCreate(name="C", kind="credit", statement_close_day=1, payment_due_day=31)
    with pytest.raises(ValueError):
        AccountCreate(name="C", kind="credit", statement_close_day=0)
    with pytest.raises(ValueError):
        AccountCreate(name="C", kind="credit", payment_due_day=32)


def test_ledger_entry_out_defaults_status() -> None:
    out = LedgerEntryOut(
        id=3,
        date=date(2026, 1, 1),
        amount="-5.00",
        payee="X",
        source="imported",
        status="imported_edited",
        match_state="can_match",
        running_balance="-5.00",
        original_amount="-5.00",
        original_date=date(2026, 1, 1),
        original_payee="X",
    )
    data = out.model_dump()
    assert data["original_fitid"] is None
    assert data["status"] == "imported_edited"


# ---- HELOC terms & lender snapshots (feature #0175) -------------------------


def test_account_terms_accept_exact_decimal_strings() -> None:
    account = AccountCreate(
        name="Line", kind="heloc", credit_limit="100000.00", interest_rate="7.375"
    )
    assert account.credit_limit == "100000.00"
    assert account.interest_rate == "7.375"


def test_account_terms_default_to_absent() -> None:
    """midinero never invents a facility's line or rate."""
    account = AccountCreate(name="Line", kind="heloc")
    assert account.credit_limit is None
    assert account.interest_rate is None


@pytest.mark.parametrize("value", ["-1", "-0.01", "abc", "", "   ", "NaN", "Infinity"])
def test_account_terms_reject_negative_and_malformed_values(value: str) -> None:
    with pytest.raises(ValueError):
        AccountCreate(name="Line", kind="heloc", credit_limit=value)
    with pytest.raises(ValueError):
        AccountUpdate(interest_rate=value)


def test_account_terms_preserve_a_genuine_zero() -> None:
    """A zero rate is a real term, not "not supplied"."""
    account = AccountCreate(name="Line", kind="heloc", interest_rate="0")
    assert account.interest_rate == "0"


def test_snapshot_accepts_a_complete_lender_report() -> None:
    snapshot = HelocSnapshotIn(
        as_of=date(2026, 8, 20),
        amount_due="412.18",
        next_due_date=date(2026, 9, 1),
        payoff_amount="42618.44",
        payoff_through_date=date(2026, 9, 5),
        interest_ytd="1820.37",
        interest_prior_year="2611.09",
        late_fees="0",
    )
    assert snapshot.amount_due == "412.18"
    # A genuine zero survives as zero, distinct from an omitted field.
    assert snapshot.late_fees == "0"


def test_snapshot_fields_are_independently_optional() -> None:
    """The lender (or the user) may supply only part of the set."""
    snapshot = HelocSnapshotIn(as_of=date(2026, 8, 20), amount_due="412.18")
    assert snapshot.payoff_amount is None
    assert snapshot.interest_ytd is None
    assert snapshot.next_due_date is None


@pytest.mark.parametrize(
    "field",
    ["amount_due", "payoff_amount", "interest_ytd", "interest_prior_year", "late_fees"],
)
def test_snapshot_money_rejects_negative_values(field: str) -> None:
    with pytest.raises(ValueError):
        HelocSnapshotIn(as_of=date(2026, 8, 20), **{field: "-1.00"})


@pytest.mark.parametrize("field", ["next_due_date", "payoff_through_date"])
def test_snapshot_sentinel_dates_become_absent(field: str) -> None:
    """The observed ``01/01/1900`` sentinel is not an overdue obligation."""
    snapshot = HelocSnapshotIn(as_of=date(2026, 8, 20), **{field: date(1900, 1, 1)})
    assert getattr(snapshot, field) is None


def test_snapshot_submission_carries_terms_and_dated_facts_together() -> None:
    submit = HelocSnapshotSubmit(
        as_of=date(2026, 8, 20),
        credit_limit="100000",
        interest_rate="7.375",
        amount_due="412.18",
    )
    assert submit.credit_limit == "100000"
    assert submit.as_of == date(2026, 8, 20)
    # Only the fields the caller actually sent are "set" — an absent term is
    # left alone, an explicit null clears it.
    assert set(submit.model_dump(exclude_unset=True)) == {
        "as_of",
        "credit_limit",
        "interest_rate",
        "amount_due",
    }


def test_account_out_exposes_heloc_terms() -> None:
    out = AccountOut(
        id=1,
        name="Line",
        kind="heloc",
        institution_name=None,
        current_balance="-42500.00",
        credit_limit="100000.00",
        interest_rate="7.375",
    )
    assert out.credit_limit == "100000.00"
    assert out.current_balance == "-42500.00"
