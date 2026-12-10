"""Tests for app.ofx — the OFX-SGML parser (targeted 100% line coverage).

Parses crafted fixtures mirroring the structural variants seen in real QFX
exports (pretty-printed, jammed no-newline, single-line credit, SAVINGS, and a
MEMO/CHECKNUM + TRNTYPE-variety case, and the ``CREDITLINE`` HELOC container).
Money is always asserted with exact ``Decimal("...")``, never float equality.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.money import MoneyValueError
from app.ofx import (
    SOURCE_BANK,
    SOURCE_CREDIT,
    SOURCE_CREDIT_LINE,
    OfxParseError,
    parse_ofx,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# ---- structural variants ----------------------------------------------------


def test_bank_verbose_pretty_printed() -> None:
    stmt = parse_ofx(_load("bank_verbose.qfx"))
    assert stmt.kind == "bank"
    assert stmt.routing_number == "253177117"
    assert stmt.account_number == "9000000201"
    assert stmt.acct_type == "CHECKING"
    assert stmt.org == "DI"
    assert stmt.fid == "253177117"
    assert stmt.institution_id == "253177117"
    assert len(stmt.transactions) == 2

    first, second = stmt.transactions
    assert first.trntype == "CREDIT"
    assert first.date == date(2026, 8, 14)
    assert first.amount == Decimal("2043.52")
    assert first.fitid == "verbose-fixture-02"
    assert first.name == "Deposit First Guild"
    assert first.memo == "PAYROLL"
    assert first.check_num is None

    assert second.trntype == "DEBIT"
    assert second.amount == Decimal("-30.00")
    assert stmt.ledger_balance == Decimal("8276.74")
    assert stmt.available_balance == Decimal("8276.74")


def test_ofx2_xml_with_closed_tags() -> None:
    """OFX 2.x is XML: declarations first, every element closed (#0417)."""
    stmt = parse_ofx(_load("ofx2_checking.ofx"))
    assert stmt.kind == "bank" and stmt.source_kind == SOURCE_BANK
    assert stmt.account_number == "SYNTH-OFX2" and stmt.acct_type == "CHECKING"
    assert stmt.ledger_balance == Decimal("2013.52")
    assert stmt.ledger_balance_asof == date(2026, 8, 14)
    assert [(t.date, t.amount, t.fitid) for t in stmt.transactions] == [
        (date(2026, 8, 14), Decimal("2043.52"), "OFX2-0001"),
        (date(2026, 8, 10), Decimal("-30.00"), "OFX2-0002"),
    ]
    assert stmt.transactions[1].memo is None


def test_bank_jammed_no_newlines() -> None:
    stmt = parse_ofx(_load("bank_jammed.qfx"))
    assert stmt.kind == "bank"
    assert stmt.routing_number == "053000219"
    assert stmt.account_number == "9000000101"
    assert stmt.acct_type == "CHECKING"
    assert [t.trntype for t in stmt.transactions] == ["CHECK", "DIRECTDEP", "FEE"]

    check, directdep, fee = stmt.transactions
    assert check.amount == Decimal("-150.00")
    assert check.check_num == "7001"
    assert check.name == "CHECK 7001"
    assert check.memo is None
    assert directdep.amount == Decimal("1200.00")
    assert fee.amount == Decimal("-5.00")


def test_credit_single_line() -> None:
    stmt = parse_ofx(_load("credit_singleline.qfx"))
    assert stmt.kind == "credit"
    assert stmt.account_number == "synthetic-card-001"
    assert stmt.routing_number is None
    assert stmt.org == "Apple Card"
    assert stmt.fid == "18940"
    assert len(stmt.transactions) == 3

    charge, payment, refund = stmt.transactions
    assert charge.trntype == "DEBIT"
    assert charge.amount == Decimal("-2.66")
    assert payment.trntype == "PAYMENT"
    assert payment.amount == Decimal("-500.00")
    assert refund.trntype == "CREDIT"
    assert refund.amount == Decimal("50.00")
    assert stmt.ledger_balance == Decimal("1234.56")
    assert stmt.available_balance == Decimal("2234.56")


def test_bank_savings_trntype_variety() -> None:
    stmt = parse_ofx(_load("bank_savings.qfx"))
    assert stmt.kind == "bank"
    assert stmt.acct_type == "SAVINGS"
    assert [t.trntype for t in stmt.transactions] == [
        "XFER",
        "INT",
        "POS",
        "DIRECTDEBIT",
        "PAYMENT",
    ]
    # signed amounts drive the running balance; the raw TRNTYPE string is kept.
    assert [t.amount for t in stmt.transactions] == [
        Decimal("-400.00"),
        Decimal("12.34"),
        Decimal("-45.67"),
        Decimal("-890.00"),
        Decimal("-234.00"),
    ]


# ---- missing / malformed inputs ---------------------------------------------


def test_missing_ofx_raises() -> None:
    with pytest.raises(OfxParseError):
        parse_ofx("not an OFX file at all")


def test_missing_account_and_balances() -> None:
    # A bank statement with no BANKACCTFROM / LEDGERBAL / AVAILBAL.
    stmt = parse_ofx(
        "<OFX><BANKMSGSRSV1><STMTRS><BANKTRANLIST>"
        "<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20260101000000[0:GMT]"
        "<TRNAMT>-1.00<FITID>1<NAME>X</STMTTRN>"
        "</BANKTRANLIST></STMTRS></BANKMSGSRSV1></OFX>"
    )
    assert stmt.kind == "bank"
    assert stmt.routing_number is None
    assert stmt.account_number is None
    assert stmt.acct_type is None
    assert stmt.org is None
    assert stmt.fid is None
    assert stmt.ledger_balance is None
    assert stmt.available_balance is None
    assert len(stmt.transactions) == 1


def test_ledger_balance_without_balamt_is_none() -> None:
    stmt = parse_ofx(
        "<OFX><BANKMSGSRSV1><STMTRS><BANKTRANLIST>"
        "<STMTTRN><TRNTYPE>X<DTPOSTED>20260101000000[0:GMT]"
        "<TRNAMT>-1.00<FITID>1<NAME>X</STMTTRN>"
        "</BANKTRANLIST><LEDGERBAL><DTASOF>20260101000000</LEDGERBAL>"
        "</STMTRS></BANKMSGSRSV1></OFX>"
    )
    assert stmt.ledger_balance is None


def test_credit_ledger_balance_asof_extracted() -> None:
    """A credit statement's LEDGERBAL records both the balance and its DTASOF."""
    stmt = parse_ofx(
        "<OFX><CREDITCARDMSGSRSV1><CCSTMTRS>"
        "<CCACCTFROM><ACCTID>a</ACCTID></CCACCTFROM>"
        "<BANKTRANLIST></BANKTRANLIST>"
        "<LEDGERBAL><BALAMT>-3920.50<DTASOF>20260817120000[0:GMT]</LEDGERBAL>"
        "</CCSTMTRS></CREDITCARDMSGSRSV1></OFX>"
    )
    assert stmt.kind == "credit"
    assert stmt.ledger_balance == Decimal("-3920.50")
    assert stmt.ledger_balance_asof == date(2026, 8, 17)


def test_ledger_balance_asof_missing_is_none() -> None:
    stmt = parse_ofx(
        "<OFX><CREDITCARDMSGSRSV1><CCSTMTRS>"
        "<CCACCTFROM><ACCTID>a</ACCTID></CCACCTFROM>"
        "<BANKTRANLIST></BANKTRANLIST>"
        "<LEDGERBAL><BALAMT>-10.00</LEDGERBAL>"
        "</CCSTMTRS></CREDITCARDMSGSRSV1></OFX>"
    )
    assert stmt.ledger_balance == Decimal("-10.00")
    assert stmt.ledger_balance_asof is None


def test_ledger_balance_asof_unparseable_is_none() -> None:
    stmt = parse_ofx(
        "<OFX><CREDITCARDMSGSRSV1><CCSTMTRS>"
        "<CCACCTFROM><ACCTID>a</ACCTID></CCACCTFROM>"
        "<BANKTRANLIST></BANKTRANLIST>"
        "<LEDGERBAL><BALAMT>-10.00<DTASOF>garbage</LEDGERBAL>"
        "</CCSTMTRS></CREDITCARDMSGSRSV1></OFX>"
    )
    assert stmt.ledger_balance_asof is None


def test_stmttrn_missing_trnamt_raises() -> None:
    with pytest.raises(OfxParseError):
        parse_ofx(
            "<OFX><BANKMSGSRSV1><STMTRS><BANKTRANLIST>"
            "<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20260101000000[0:GMT]"
            "<FITID>1<NAME>X</STMTTRN>"
            "</BANKTRANLIST></STMTRS></BANKMSGSRSV1></OFX>"
        )


def test_stmttrn_missing_dtposted_raises() -> None:
    with pytest.raises(OfxParseError):
        parse_ofx(
            "<OFX><BANKMSGSRSV1><STMTRS><BANKTRANLIST>"
            "<STMTTRN><TRNTYPE>DEBIT<TRNAMT>-1.00<FITID>1<NAME>X</STMTTRN>"
            "</BANKTRANLIST></STMTRS></BANKMSGSRSV1></OFX>"
        )


def test_unparseable_date_raises() -> None:
    with pytest.raises(OfxParseError):
        parse_ofx(
            "<OFX><BANKMSGSRSV1><STMTRS><BANKTRANLIST>"
            "<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>garbage<TRNAMT>-1.00"
            "<FITID>1<NAME>X</STMTTRN>"
            "</BANKTRANLIST></STMTRS></BANKMSGSRSV1></OFX>"
        )


def test_malformed_trnamt_is_money_error() -> None:
    with pytest.raises(MoneyValueError):
        parse_ofx(
            "<OFX><BANKMSGSRSV1><STMTRS><BANKTRANLIST>"
            "<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20260101000000[0:GMT]"
            "<TRNAMT>abc<FITID>1<NAME>X</STMTTRN>"
            "</BANKTRANLIST></STMTRS></BANKMSGSRSV1></OFX>"
        )


def test_noise_tags_and_truncation_tolerated() -> None:
    # Comment, self-closing tag, and a dangling '<' with no '>' are all skipped
    # without disturbing the transaction extraction.
    stmt = parse_ofx(
        "<OFX><!-- a comment --><X/><BANKMSGSRSV1><STMTRS><BANKTRANLIST>"
        "<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20260101000000[0:GMT]"
        "<TRNAMT>9.99<FITID>1<NAME>OK</STMTTRN>"
        "</BANKTRANLIST></STMTRS></BANKMSGSRSV1></OFX></NOPE><unterminated"
    )
    assert len(stmt.transactions) == 1
    assert stmt.transactions[0].amount == Decimal("9.99")


def test_institution_id_falls_back_to_org() -> None:
    stmt = parse_ofx(
        "<OFX><CREDITCARDMSGSRSV1><CCSTMTRS>"
        "<CCACCTFROM><ACCTID>a</ACCTID></CCACCTFROM>"
        "<FI><ORG>OnlyOrg</ORG></FI>"
        "</CCSTMTRS></CREDITCARDMSGSRSV1></OFX>"
    )
    assert stmt.kind == "credit"
    assert stmt.org == "OnlyOrg"
    assert stmt.fid is None
    assert stmt.institution_id == "OnlyOrg"


# ---- CREDITLINE (HELOC) recognition, story #0177 ----------------------------


def test_credit_line_statement_is_recognized_in_the_bank_container() -> None:
    """The observed HELOC export ships in ``BANKMSGSRSV1`` and is distinguished
    only by ``ACCTTYPE=CREDITLINE`` — the parser must surface that, or a draw
    would be filed as a checking withdrawal."""
    stmt = parse_ofx(_load("heloc_credit_line.qfx"))
    assert stmt.kind == "bank"
    assert stmt.acct_type == "CREDITLINE"
    assert stmt.is_credit_line is True
    assert stmt.source_kind == SOURCE_CREDIT_LINE


def test_credit_line_balances_and_signs_survive_parsing_unchanged() -> None:
    """Both reported balances are negative in the export even though the
    lender's website shows positive debt and positive available credit. The
    parser stores exactly what the file said."""
    stmt = parse_ofx(_load("heloc_credit_line.qfx"))
    assert stmt.ledger_balance == Decimal("-42500.00")
    assert stmt.available_balance == Decimal("-57500.00")
    assert stmt.ledger_balance_asof == date(2026, 8, 15)

    by_fitid = {t.fitid: t for t in stmt.transactions}
    # A draw lowers the balance; a payment raises it.
    assert by_fitid["HELOC20260810A"].amount == Decimal("-1500.00")
    assert by_fitid["HELOC20260805A"].amount == Decimal("750.00")
    # A zero-dollar rate-change event is a real ledger row, not noise.
    assert by_fitid["HELOC20260715R"].amount == Decimal("0.00")
    assert by_fitid["HELOC20260715R"].name == "LOAN RATE CHANGE"


def test_credit_line_detection_tolerates_case_and_padding() -> None:
    stmt = parse_ofx(
        "<OFX><BANKMSGSRSV1><STMTRS><BANKACCTFROM><ACCTID>x"
        "<ACCTTYPE> creditline </ACCTTYPE></BANKACCTFROM></STMTRS>"
        "</BANKMSGSRSV1></OFX>"
    )
    assert stmt.is_credit_line is True


def test_ordinary_bank_and_credit_statements_are_not_credit_lines() -> None:
    """Existing checking/savings/credit-card behavior is unchanged."""
    checking = parse_ofx(_load("bank_verbose.qfx"))
    assert checking.is_credit_line is False
    assert checking.source_kind == SOURCE_BANK

    savings = parse_ofx(_load("bank_savings.qfx"))
    assert savings.is_credit_line is False
    assert savings.source_kind == SOURCE_BANK

    card = parse_ofx(_load("credit_singleline.qfx"))
    assert card.is_credit_line is False
    assert card.source_kind == SOURCE_CREDIT


def test_a_statement_without_an_account_type_is_an_ordinary_bank_source() -> None:
    stmt = parse_ofx("<OFX><BANKMSGSRSV1><STMTRS></STMTRS></BANKMSGSRSV1></OFX>")
    assert stmt.acct_type is None
    assert stmt.is_credit_line is False
    assert stmt.source_kind == SOURCE_BANK
