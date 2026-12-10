"""DB-free tests for app.services — parsing and override-snapshot orchestration.

The repository functions are stubbed so the business orchestration (first-edit
override retention, planning, amount coercion) is verified without a database.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

import app.repositories as repo
import app.services as services
from app.models import Account, AccountKind, EntryKind, EntrySource, LedgerEntry
from app.ofx import OfxParseError

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class _FakeSession:
    """Minimal async session used only for the code paths services touches."""

    def __init__(self) -> None:
        self.flushed = 0
        self.committed = 0

    async def flush(self) -> None:
        self.flushed += 1

    async def commit(self) -> None:
        self.committed += 1


# ---- parse_file (pure) ------------------------------------------------------


def test_parse_file_bank() -> None:
    data = (FIXTURES / "bank_verbose.qfx").read_bytes()
    stmt, identifier, kind = services.parse_file(data)
    assert stmt.kind == "bank"
    assert kind == "bank"
    assert identifier.account_number == "9000000201"
    assert identifier.routing_number == "253177117"


def test_parse_file_credit_kind() -> None:
    data = (FIXTURES / "credit_singleline.qfx").read_bytes()
    stmt, identifier, kind = services.parse_file(data)
    assert stmt.kind == "credit"
    assert kind == "credit"
    assert identifier.account_number == "synthetic-card-001"


def test_parse_file_credit_line_keeps_the_bank_natural_key() -> None:
    """A HELOC arrives in the bank container, so its identifier stays a bank
    natural key (routing + account number) — only the *account* kind differs."""
    data = (FIXTURES / "heloc_credit_line.qfx").read_bytes()
    stmt, identifier, kind = services.parse_file(data)
    assert stmt.source_kind == "heloc"
    assert kind == "bank"
    assert identifier.kind == "bank"
    assert identifier.routing_number == "000000000"
    assert identifier.account_number == "000000000000"


# ---- statement -> account-kind routing (story #0177) ------------------------


def _stmt(name: str):
    return services.parse_file((FIXTURES / name).read_bytes())[0]


def _account(kind: str) -> Account:
    return Account(id=1, name="X", kind=AccountKind(kind), opening_balance=Decimal("0"))


@pytest.mark.parametrize(
    ("fixture", "expected"),
    [
        ("bank_verbose.qfx", AccountKind.CHECKING),
        ("credit_singleline.qfx", AccountKind.CREDIT),
        ("heloc_credit_line.qfx", AccountKind.HELOC),
    ],
)
def test_new_account_kind_follows_the_statement(fixture: str, expected) -> None:
    """The file — not the user — determines the kind created on first import."""
    assert services.new_account_kind_for(_stmt(fixture)) == expected


@pytest.mark.parametrize("kind", ["checking", "savings"])
def test_a_bank_statement_accepts_checking_and_savings(kind: str) -> None:
    services.require_matching_account_kind(_stmt("bank_verbose.qfx"), _account(kind))


@pytest.mark.parametrize("kind", ["credit", "heloc"])
def test_a_bank_statement_is_refused_by_credit_and_heloc_accounts(kind: str) -> None:
    with pytest.raises(ValueError, match="checking or savings"):
        services.require_matching_account_kind(
            _stmt("bank_verbose.qfx"), _account(kind)
        )


@pytest.mark.parametrize("kind", ["checking", "savings", "heloc"])
def test_a_card_statement_is_refused_by_every_non_credit_account(kind: str) -> None:
    with pytest.raises(ValueError, match="credit account"):
        services.require_matching_account_kind(
            _stmt("credit_singleline.qfx"), _account(kind)
        )


def test_a_card_statement_accepts_a_credit_account() -> None:
    services.require_matching_account_kind(
        _stmt("credit_singleline.qfx"), _account("credit")
    )


def test_a_credit_line_statement_accepts_only_a_heloc_account() -> None:
    services.require_matching_account_kind(
        _stmt("heloc_credit_line.qfx"), _account("heloc")
    )


@pytest.mark.parametrize("kind", ["checking", "savings", "credit"])
def test_a_credit_line_statement_is_refused_elsewhere(kind: str) -> None:
    """A draw is negative and a payment positive; filing them in a checking
    account would read those signs backwards."""
    with pytest.raises(ValueError, match="HELOC account"):
        services.require_matching_account_kind(
            _stmt("heloc_credit_line.qfx"), _account(kind)
        )


def test_account_kind_stored_as_a_plain_string_is_still_checked() -> None:
    """Rows loaded with a raw string kind route the same way as enum members."""
    raw = Account(id=2, name="Raw", kind="heloc", opening_balance=Decimal("0"))
    services.require_matching_account_kind(_stmt("heloc_credit_line.qfx"), raw)
    with pytest.raises(ValueError, match="checking or savings"):
        services.require_matching_account_kind(_stmt("bank_verbose.qfx"), raw)


def test_parse_file_invalid_raises() -> None:
    with pytest.raises(OfxParseError):
        services.parse_file(b"not an ofx file")


async def test_auto_label_imported_entries_persists_inferred_assignments(
    monkeypatch,
) -> None:
    entries = [
        LedgerEntry(id=10, payee="Acme Market 999"),
        LedgerEntry(id=11, payee="Unrelated"),
    ]

    async def fake_list_tagged_payees(_session):
        return [
            (1, "Acme Market 123", 7),
            (2, "ACME MARKET 456", 7),
        ]

    saved: list[tuple[int, int]] = []

    async def fake_add_assignments(_session, assignments):
        saved.extend(assignments)

    monkeypatch.setattr(repo, "list_labelled_payees", fake_list_tagged_payees)
    monkeypatch.setattr(repo, "set_entry_label_assignments", fake_add_assignments)

    await services.auto_label_imported_entries(_FakeSession(), entries)
    assert saved == [(10, 7)]


async def test_auto_label_picks_the_label_with_the_most_similar_entries(
    monkeypatch,
) -> None:
    entries = [LedgerEntry(id=10, payee="Acme Market 999")]
    history = [
        (1, "Acme Market 1", 7),
        (2, "Acme Market 2", 7),
        (3, "Acme Market 3", 8),
        (4, "Acme Market 4", 8),
        (5, "Acme Market 5", 8),
    ]
    assert await _auto_label(monkeypatch, entries, history) == [(10, 8)]


async def test_auto_label_gives_no_label_on_a_tie(monkeypatch) -> None:
    entries = [LedgerEntry(id=10, payee="Acme Market 999")]
    history = [
        (1, "Acme Market 1", 7),
        (2, "Acme Market 2", 7),
        (3, "Acme Market 3", 8),
        (4, "Acme Market 4", 8),
    ]
    assert await _auto_label(monkeypatch, entries, history) == []


async def test_auto_label_imported_entries_skips_empty_batch(monkeypatch) -> None:
    async def unexpected(_session):
        raise AssertionError("history should not be loaded for an empty import")

    monkeypatch.setattr(repo, "list_labelled_payees", unexpected)
    await services.auto_label_imported_entries(_FakeSession(), [])


# ---- pure helpers -----------------------------------------------------------


def test_parse_ledger_amount_coerces_string() -> None:
    assert services.parse_ledger_amount("-12.50") == Decimal("-12.50")


def test_build_edit() -> None:
    edit = services.build_edit(date(2026, 2, 3), "25.00", "Payee", "memo", "1234")
    assert edit.entry_date == date(2026, 2, 3)
    assert edit.amount == Decimal("25.00")
    assert edit.payee == "Payee"
    assert edit.memo == "memo"
    assert edit.check_num == "1234"


# ---- kind sign derivation (issue #0037) --------------------------------------


def test_apply_kind_sign_withdrawal_is_negative() -> None:
    assert services.apply_kind_sign(EntryKind.WITHDRAWAL, Decimal("12.25")) == Decimal(
        "-12.25"
    )
    # A stray sign on the input is stripped to the magnitude before signing.
    assert services.apply_kind_sign(EntryKind.WITHDRAWAL, Decimal("-5.00")) == Decimal(
        "-5.00"
    )


def test_apply_kind_sign_deposit_is_positive() -> None:
    assert services.apply_kind_sign(EntryKind.DEPOSIT, Decimal("300.00")) == Decimal(
        "300.00"
    )
    assert services.apply_kind_sign(EntryKind.DEPOSIT, Decimal("-1.25")) == Decimal(
        "1.25"
    )


def test_apply_kind_sign_manual_stores_verbatim() -> None:
    assert services.apply_kind_sign(EntryKind.MANUAL, Decimal("-9.00")) == Decimal(
        "-9.00"
    )
    assert services.apply_kind_sign(EntryKind.MANUAL, Decimal("7.50")) == Decimal(
        "7.50"
    )


@pytest.mark.asyncio
async def test_update_ledger_edit_keeps_sign_from_kind(monkeypatch) -> None:
    """Editing the amount of a kinded row re-derives the sign from its kind."""
    entry = LedgerEntry(
        id=5,
        account_id=1,
        date=date(2026, 1, 1),
        amount=Decimal("-10.00"),
        kind=EntryKind.WITHDRAWAL,
        payee="Coffee",
        source=EntrySource.MANUAL,
    )

    session = _FakeSession()
    updated = await services.update_ledger_entry(
        session, entry, {"amount": "15.00", "kind": EntryKind.WITHDRAWAL}
    )
    assert updated.amount == Decimal("-15.00")
    assert updated.kind == EntryKind.WITHDRAWAL
    assert session.committed == 1


@pytest.mark.asyncio
async def test_update_ledger_deposit_amount_stays_positive() -> None:
    entry = LedgerEntry(
        id=6,
        account_id=1,
        date=date(2026, 1, 2),
        amount=Decimal("100.00"),
        kind=EntryKind.DEPOSIT,
        payee="Paycheck",
        source=EntrySource.MANUAL,
    )

    session = _FakeSession()
    updated = await services.update_ledger_entry(session, entry, {"amount": "250.00"})
    assert updated.amount == Decimal("250.00")
    assert updated.kind == EntryKind.DEPOSIT


# ---- update_ledger_entry override snapshot ----------------------------------


@pytest.mark.asyncio
async def test_first_edit_of_imported_snapshots_override(monkeypatch) -> None:
    entry = LedgerEntry(
        account_id=1,
        date=date(2026, 1, 1),
        amount=Decimal("-5.00"),
        payee="Original",
        memo=None,
        check_num=None,
        source=EntrySource.IMPORTED,
        fitid="fit-1",
    )

    created: list[dict] = []

    async def fake_get_override(_session, _entry_id):
        return None

    async def fake_create_override(_session, **kwargs):
        created.append(kwargs)
        return None

    monkeypatch.setattr(repo, "get_override", fake_get_override)
    monkeypatch.setattr(repo, "create_override", fake_create_override)

    session = _FakeSession()
    updated = await services.update_ledger_entry(
        session, entry, {"amount": "-9.00", "payee": "Edited Payee"}
    )

    assert updated.amount == Decimal("-9.00")
    assert updated.payee == "Edited Payee"
    assert len(created) == 1
    assert created[0]["original_amount"] == Decimal("-5.00")
    assert created[0]["original_payee"] == "Original"
    assert created[0]["original_fitid"] == "fit-1"
    assert session.flushed == 1
    assert session.committed == 1


@pytest.mark.asyncio
async def test_first_edit_of_money_imported_snapshots_override(monkeypatch) -> None:
    """A Money-imported row also snapshots originals on first edit (issue #0015)."""
    entry = LedgerEntry(
        account_id=1,
        date=date(2026, 1, 1),
        amount=Decimal("-5.00"),
        payee="Original",
        memo=None,
        check_num=None,
        source=EntrySource.MONEY_IMPORTED,
        fitid="mny:1",
    )

    created: list[dict] = []

    async def fake_get_override(_session, _entry_id):
        return None

    async def fake_create_override(_session, **kwargs):
        created.append(kwargs)
        return None

    monkeypatch.setattr(repo, "get_override", fake_get_override)
    monkeypatch.setattr(repo, "create_override", fake_create_override)

    session = _FakeSession()
    updated = await services.update_ledger_entry(
        session, entry, {"amount": "-9.00", "payee": "Edited Payee"}
    )

    assert updated.amount == Decimal("-9.00")
    assert updated.payee == "Edited Payee"
    assert len(created) == 1
    assert created[0]["original_amount"] == Decimal("-5.00")
    assert created[0]["original_payee"] == "Original"
    assert created[0]["original_fitid"] == "mny:1"


@pytest.mark.asyncio
async def test_second_edit_does_not_resnapshost(monkeypatch) -> None:
    entry = LedgerEntry(
        account_id=1,
        date=date(2026, 1, 1),
        amount=Decimal("-5.00"),
        payee="Original",
        source=EntrySource.IMPORTED,
        fitid="fit-1",
    )
    sentinel = object()

    async def fake_get_override(_session, _entry_id):
        return sentinel  # an override already exists

    created: list = []

    async def fake_create_override(_session, **kwargs):
        created.append(kwargs)
        return None

    monkeypatch.setattr(repo, "get_override", fake_get_override)
    monkeypatch.setattr(repo, "create_override", fake_create_override)

    session = _FakeSession()
    updated = await services.update_ledger_entry(
        session, entry, {"payee": "Edited Again"}
    )
    assert updated.payee == "Edited Again"
    assert created == []


@pytest.mark.asyncio
async def test_edit_manual_never_snapshots(monkeypatch) -> None:
    entry = LedgerEntry(
        account_id=1,
        date=date(2026, 1, 1),
        amount=Decimal("1.00"),
        payee="Manual",
        source=EntrySource.MANUAL,
    )
    created: list = []

    async def fake_create_override(_session, **kwargs):
        created.append(kwargs)
        return None

    monkeypatch.setattr(repo, "get_override", fake_get_override_none)
    monkeypatch.setattr(repo, "create_override", fake_create_override)

    session = _FakeSession()
    await services.update_ledger_entry(session, entry, {"memo": "note"})
    assert entry.memo == "note"
    assert created == []


async def fake_get_override_none(_session, _entry_id):
    return None


async def _auto_label(monkeypatch, entries, history) -> list[tuple[int, int]]:
    """Run auto-labelling over ``history`` and return the assignments it saved."""

    async def fake_list_labelled_payees(_session):
        return history

    saved: list[tuple[int, int]] = []

    async def fake_set_assignments(_session, assignments):
        saved.extend(assignments)

    monkeypatch.setattr(repo, "list_labelled_payees", fake_list_labelled_payees)
    monkeypatch.setattr(repo, "set_entry_label_assignments", fake_set_assignments)
    await services.auto_label_imported_entries(_FakeSession(), entries)
    return saved
