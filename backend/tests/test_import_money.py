"""Unit tests for the MS Money import boundary."""

from __future__ import annotations

from datetime import date

import pytest

from app import importmoney
from app.importmoney import (
    MoneyPosting,
    MoneySeriesRow,
    build_account_openings,
    build_account_summaries,
    frequency_key_for_label,
    normalize_row,
)

# --- frequency mapping ---------------------------------------------------------


def test_frequency_key_for_label_all_known() -> None:
    assert frequency_key_for_label("Only once") == "once"
    assert frequency_key_for_label("Daily") == "daily"
    assert frequency_key_for_label("Weekly") == "weekly"
    assert frequency_key_for_label("Every other week") == "biweekly"
    assert frequency_key_for_label("Twice a month") == "semimonthly"
    assert frequency_key_for_label("Monthly") == "monthly"
    assert frequency_key_for_label("Every other month") == "bimonthly"
    assert frequency_key_for_label("Every three months") == "quarterly"
    assert frequency_key_for_label("Yearly") == "yearly"
    assert frequency_key_for_label("Twice a year") == "semiannual"


def test_frequency_key_for_label_unknown_raises() -> None:
    with pytest.raises(ValueError):
        frequency_key_for_label("Every 14 minutes")


# --- normalization -------------------------------------------------------------


def _row(**over: object) -> dict:
    base = {
        "kind": "bill",
        "payee": "Acme Power",
        "amount": "-123.45",
        "frequency": "Monthly",
        "next_due": "2026-09-01",
        "last_posted": "2026-08-01",
        "account": "Checking",
    }
    base.update(over)
    return base


def test_normalize_bill_signed_amount() -> None:
    r = normalize_row(_row(), date(2026, 8, 18))
    assert r.kind == "bill"
    assert r.amount == "123.45"
    assert r.frequency == "monthly"
    assert r.frequency_label == "Monthly"
    assert r.money_account == "Checking"
    assert r.next_due == date(2026, 9, 1)
    assert r.last_posted == date(2026, 8, 1)
    assert r.long_unpaid is False


def test_normalize_deposit() -> None:
    r = normalize_row(_row(amount="500.00", kind="deposit"), date(2026, 8, 18))
    assert r.kind == "deposit"
    assert r.amount == "500.00"


def test_normalize_long_unpaid_when_never_posted() -> None:
    r = normalize_row(_row(last_posted=""), date(2026, 8, 18))
    assert r.last_posted is None
    assert r.long_unpaid is True


def test_normalize_long_unpaid_when_very_old() -> None:
    r = normalize_row(_row(last_posted="2022-01-01"), date(2026, 8, 18))
    assert r.long_unpaid is True


def test_normalize_recently_posted_not_long_unpaid() -> None:
    r = normalize_row(_row(last_posted="2025-01-01"), date(2026, 8, 18))
    assert r.long_unpaid is False


def test_normalize_missing_next_due_raises() -> None:
    with pytest.raises(ValueError):
        normalize_row(_row(next_due=""), date(2026, 8, 18))


def test_normalize_empty_payee_raises() -> None:
    with pytest.raises(ValueError):
        normalize_row(_row(payee=""), date(2026, 8, 18))


def test_normalize_unknown_frequency_raises() -> None:
    with pytest.raises(ValueError):
        normalize_row(_row(frequency="Every 14 minutes"), date(2026, 8, 18))


# --- account summaries ---------------------------------------------------------


def test_build_account_summaries() -> None:
    rows = [
        MoneySeriesRow(
            "bill",
            "A",
            "10",
            "monthly",
            "Monthly",
            date(2026, 1, 1),
            None,
            False,
            "Checking",
        ),
        MoneySeriesRow(
            "deposit",
            "B",
            "20",
            "monthly",
            "Monthly",
            date(2026, 1, 1),
            None,
            False,
            "Checking",
        ),
        MoneySeriesRow(
            "bill",
            "C",
            "30",
            "monthly",
            "Monthly",
            date(2026, 1, 1),
            None,
            False,
            "Savings",
        ),
    ]
    out = build_account_summaries(rows)
    assert [(a.name, a.bill_count, a.deposit_count) for a in out] == [
        ("Checking", 1, 1),
        ("Savings", 1, 0),
    ]


# --- account kind inference ---------------------------------------------------


def test_infer_account_kind_defaults_and_guesses() -> None:
    assert importmoney.infer_account_kind("Checking") == "checking"
    assert importmoney.infer_account_kind("My Checking") == "checking"
    assert importmoney.infer_account_kind("High Yield Savings") == "savings"
    assert importmoney.infer_account_kind("Bills Savings") == "savings"


# --- register normalization (issue #0013) -------------------------------------


def test_parse_money_amount_signed_and_rounded() -> None:
    assert importmoney.parse_money_amount("-40.9600") == "-40.96"
    assert importmoney.parse_money_amount("1829.0000") == "1829.00"
    assert importmoney.parse_money_amount("0.0000") == "0.00"
    assert importmoney.parse_money_amount(None) == "0.00"
    assert importmoney.parse_money_amount("") == "0.00"
    assert importmoney.parse_money_amount("not-a-number") == "0.00"


def test_parse_money_amount_handles_unicode_minus() -> None:
    # Money sometimes emits a U+2212 minus; it must normalize to a signed Decimal.
    assert importmoney.parse_money_amount("\u2212100.0000") == "-100.00"


def test_money_fitid_prefixes_htrn() -> None:
    assert importmoney.money_fitid("12345") == "mny:12345"
    assert importmoney.money_fitid(None) == "mny:"
    assert importmoney.money_fitid(" 99 ") == "mny:99"


def test_resolve_posting_payee_fallbacks() -> None:
    # A real payee wins; else memo; else the account; else "(unknown)".
    assert (
        importmoney.resolve_posting_payee("Acme Gas", "memo", "Checking") == "Acme Gas"
    )
    assert importmoney.resolve_posting_payee("", "05/12 CARD PAYMENT", "Checking") == (
        "05/12 CARD PAYMENT"
    )
    assert importmoney.resolve_posting_payee("", "", "Checking") == ("Checking")
    assert importmoney.resolve_posting_payee("", "", "") == "(unknown)"


def test_build_posting_summaries_counts_by_account() -> None:
    postings = [
        MoneyPosting("Checking", "A", None, "-10.00", date(2026, 1, 1), "mny:1", None),
        MoneyPosting("Checking", "B", None, "20.00", date(2026, 1, 2), "mny:2", None),
        MoneyPosting("Savings", "C", None, "-5.00", date(2026, 1, 3), "mny:3", None),
    ]
    out = importmoney.build_posting_summaries(postings)
    assert dict(out) == {
        "Checking": 2,
        "Savings": 1,
    }


def test_build_account_openings_parses_cents() -> None:
    """The parser surfaces ACCT.amtOpen per account, rounded to cents."""

    class _Book:
        def account_openings(self) -> dict[str, str]:
            return {
                "Checking": "1500.0000",
                "Savings": "",
            }

    out = build_account_openings(_Book())
    assert out == {"Checking": "1500.00", "Savings": "0.00"}


def test_cleared_status_is_unmapped() -> None:
    assert importmoney.cleared_is_mapped("0") is False
    assert importmoney.cleared_is_mapped("1") is False
    assert importmoney.cleared_is_mapped("2") is False


def test_import_does_not_auto_enter_occurrences() -> None:
    # An imported posting is ledger history only; it never marks an occurrence
    # `entered` — that stays a Phase-5/6 user acceptance. (Written decision.)
    assert (
        importmoney.posting_marks_occurrence_entered(date(2026, 1, 1), date(2026, 1, 1))
        is False
    )
    assert (
        importmoney.posting_marks_occurrence_entered(date(2026, 6, 1), date(2026, 1, 1))
        is False
    )
