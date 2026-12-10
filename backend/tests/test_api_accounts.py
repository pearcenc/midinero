"""DB-free unit tests for the accounts API router (direct handler calls).

Calling the handler functions directly (with a stubbed repository) traces their
bodies for coverage, complementing the integration tests that exercise the same
routes end-to-end against a real database.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException

from app import clock
from app.api import accounts
from app.heloc import SNAPSHOT_STALE_AFTER_DAYS
from app.models import Account, AccountIdentifier, AccountKind, HelocSnapshot
from app.schemas import (
    AccountCreate,
    AccountUpdate,
    HelocSnapshotSubmit,
    IdentifierCreate,
)


class _Session:
    """Minimal async session used by the router handlers (commit/flush only)."""

    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1

    async def flush(self) -> None:
        pass


def _account(kind: str, name: str = "X") -> Account:
    return Account(
        id=1,
        name=name,
        kind=AccountKind(kind),
        institution_name=None,
        opening_balance=Decimal("0"),
    )


async def test_list_accounts(monkeypatch) -> None:
    async def fake_list(_s) -> list[Account]:
        return [_account("checking", "A"), _account("credit", "B")]

    async def fake_balance(_s, _account_id) -> Decimal:
        return Decimal("1.25")

    monkeypatch.setattr(accounts.repo, "list_accounts", fake_list)
    monkeypatch.setattr(accounts.repo, "account_balance", fake_balance)

    out = await accounts.list_accounts(_Session())
    assert [a.name for a in out] == ["A", "B"]
    assert out[0].current_balance == "1.25"


async def test_create_account(monkeypatch) -> None:
    async def fake_create(_s, **kw) -> Account:
        return _account(kw["kind"], kw["name"])

    monkeypatch.setattr(accounts.repo, "create_account", fake_create)
    session = _Session()
    out = await accounts.create_account(
        AccountCreate(name="N", kind="checking"), session
    )
    assert out.name == "N"
    assert out.kind == "checking"
    assert out.opening_balance == "0"
    assert session.commits == 1


async def test_create_account_with_opening_balance(monkeypatch) -> None:
    captured: dict = {}

    async def fake_create(_s, **kw) -> Account:
        captured.update(kw)
        return _account(kw["kind"], kw["name"])

    monkeypatch.setattr(accounts.repo, "create_account", fake_create)
    out = await accounts.create_account(
        AccountCreate(name="N", kind="checking", opening_balance="1250.00"),
        _Session(),
    )
    assert out.opening_balance == "0"
    assert captured["opening_balance"] == Decimal("1250.00")


async def test_create_credit_account_defaults_cycle_fields(monkeypatch) -> None:
    """AC.1 — a new credit card defaults its statement cycle to close-26/due-24."""
    captured: dict = {}

    async def fake_create(_s, **kw) -> Account:
        captured.update(kw)
        return _account(kw["kind"], kw["name"])

    monkeypatch.setattr(accounts.repo, "create_account", fake_create)
    await accounts.create_account(AccountCreate(name="C", kind="credit"), _Session())
    assert captured["statement_close_day"] == 26
    assert captured["payment_due_day"] == 24


async def test_create_account_explicit_cycle_fields_override_defaults(
    monkeypatch,
) -> None:
    captured: dict = {}

    async def fake_create(_s, **kw) -> Account:
        captured.update(kw)
        return _account(kw["kind"], kw["name"])

    monkeypatch.setattr(accounts.repo, "create_account", fake_create)
    await accounts.create_account(
        AccountCreate(
            name="C", kind="credit", statement_close_day=12, payment_due_day=20
        ),
        _Session(),
    )
    assert captured["statement_close_day"] == 12
    assert captured["payment_due_day"] == 20


async def test_update_account_opening_balance(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account:
        return _account("checking")

    async def fake_update(_s, account, updates) -> Account:
        account.opening_balance = updates["opening_balance"]
        return account

    async def fake_balance(_s, _account_id) -> Decimal:
        return Decimal("999.00")

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    monkeypatch.setattr(accounts.repo, "update_account", fake_update)
    monkeypatch.setattr(accounts.repo, "account_balance", fake_balance)

    out = await accounts.update_account(
        1, AccountUpdate(opening_balance="777.00"), _Session()
    )
    assert out.opening_balance == "777.00"
    assert out.current_balance == "999.00"


async def test_update_account_statement_cycle_fields(monkeypatch) -> None:
    """AC.2 — PATCH persists the two statement-cycle day-of-month fields."""

    async def fake_get(_s, _account_id) -> Account:
        return _account("credit")

    async def fake_update(_s, account, updates) -> Account:
        account.statement_close_day = updates["statement_close_day"]
        account.payment_due_day = updates["payment_due_day"]
        return account

    async def fake_balance(_s, _account_id) -> Decimal:
        return Decimal("0.00")

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    monkeypatch.setattr(accounts.repo, "update_account", fake_update)
    monkeypatch.setattr(accounts.repo, "account_balance", fake_balance)

    out = await accounts.update_account(
        1,
        AccountUpdate(statement_close_day=12, payment_due_day=20),
        _Session(),
    )
    assert out.statement_close_day == 12
    assert out.payment_due_day == 20


async def test_update_account_404(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account | None:
        return None

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    with pytest.raises(HTTPException) as exc:
        await accounts.update_account(
            1, AccountUpdate(opening_balance="1.00"), _Session()
        )
    assert exc.value.status_code == 404


async def test_get_account_found(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account:
        return _account("savings")

    async def fake_balance(_s, _account_id) -> Decimal:
        return Decimal("-5.00")

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    monkeypatch.setattr(accounts.repo, "account_balance", fake_balance)

    out = await accounts.get_account(1, _Session())
    assert out.current_balance == "-5.00"
    assert out.kind == "savings"


async def test_get_account_404(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account | None:
        return None

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    with pytest.raises(HTTPException) as exc:
        await accounts.get_account(1, _Session())
    assert exc.value.status_code == 404


async def test_delete_account_success(monkeypatch) -> None:
    async def fake_delete(_s, _account_id) -> bool:
        return True

    monkeypatch.setattr(accounts.repo, "delete_account", fake_delete)
    session = _Session()
    resp = await accounts.delete_account(1, session)
    assert resp.status_code == 204
    assert session.commits == 1


async def test_delete_account_404(monkeypatch) -> None:
    async def fake_delete(_s, _account_id) -> bool:
        return False

    monkeypatch.setattr(accounts.repo, "delete_account", fake_delete)
    with pytest.raises(HTTPException) as exc:
        await accounts.delete_account(1, _Session())
    assert exc.value.status_code == 404


async def test_list_identifiers(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account:
        return _account("checking")

    def ident(i: int) -> AccountIdentifier:
        return AccountIdentifier(
            id=i,
            account_id=1,
            kind="bank",
            routing_number="R",
            account_number=f"A{i}",
            institution_id="F",
        )

    async def fake_list(_s, _account_id) -> list[AccountIdentifier]:
        return [ident(1), ident(2)]

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    monkeypatch.setattr(accounts.repo, "list_identifiers", fake_list)

    out = await accounts.list_identifiers(1, _Session())
    assert [o.account_number for o in out] == ["A1", "A2"]


async def test_list_identifiers_404(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account | None:
        return None

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    with pytest.raises(HTTPException) as exc:
        await accounts.list_identifiers(1, _Session())
    assert exc.value.status_code == 404


async def test_create_identifier_success(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account:
        return _account("credit")

    async def fake_find(_s, **_kw):
        return None

    async def fake_create(_s, **kw) -> AccountIdentifier:
        return AccountIdentifier(
            id=9,
            account_id=1,
            kind=kw["kind"],
            routing_number=kw["routing_number"],
            account_number=kw["account_number"],
            institution_id=kw["institution_id"],
        )

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    monkeypatch.setattr(accounts.repo, "get_identifier", fake_find)
    monkeypatch.setattr(accounts.repo, "create_identifier", fake_create)

    out = await accounts.create_identifier(
        1,
        IdentifierCreate(kind="credit", account_number="Z"),
        _Session(),
    )
    assert out.account_number == "Z"
    assert out.kind == "credit"


async def test_create_identifier_404(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account | None:
        return None

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    with pytest.raises(HTTPException) as exc:
        await accounts.create_identifier(
            1, IdentifierCreate(kind="bank", account_number="Z"), _Session()
        )
    assert exc.value.status_code == 404


async def test_create_identifier_conflict(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account:
        return _account("checking")

    async def fake_find(_s, **_kw) -> AccountIdentifier:
        return AccountIdentifier(id=1, account_id=1, kind="bank", account_number="Z")

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    monkeypatch.setattr(accounts.repo, "get_identifier", fake_find)

    with pytest.raises(HTTPException) as exc:
        await accounts.create_identifier(
            1, IdentifierCreate(kind="bank", account_number="Z"), _Session()
        )
    assert exc.value.status_code == 409


# ---- HELOC terms, snapshots, and the composed detail (stories #0178/#0179) ---


def _heloc(
    credit_limit: str | None = "100000.00", interest_rate: str | None = "7.375"
) -> Account:
    return Account(
        id=7,
        name="Home Equity Line",
        kind=AccountKind.HELOC,
        institution_name=None,
        opening_balance=Decimal("0"),
        credit_limit=Decimal(credit_limit) if credit_limit is not None else None,
        interest_rate=Decimal(interest_rate) if interest_rate is not None else None,
    )


def _snapshot(**overrides) -> HelocSnapshot:
    fields = {
        "id": 3,
        "account_id": 7,
        "as_of": clock.today(),
        "amount_due": Decimal("412.18"),
        "next_due_date": clock.today() + timedelta(days=10),
        "payoff_amount": Decimal("42618.44"),
        "payoff_through_date": None,
        "interest_ytd": Decimal("1820.37"),
        "interest_prior_year": Decimal("2611.09"),
        "late_fees": Decimal("0"),
    }
    fields.update(overrides)
    return HelocSnapshot(**fields)


def _wire_heloc(
    monkeypatch,
    account: Account,
    snapshot: HelocSnapshot | None,
    balance: str = "-42500.00",
) -> None:
    async def fake_get(_s, _account_id) -> Account:
        return account

    async def fake_balance(_s, _account_id) -> Decimal:
        return Decimal(balance)

    async def fake_latest(_s, _account_id) -> HelocSnapshot | None:
        return snapshot

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    monkeypatch.setattr(accounts.repo, "account_balance", fake_balance)
    monkeypatch.setattr(accounts.repo, "latest_heloc_snapshot", fake_latest)


async def test_account_out_exposes_heloc_terms(monkeypatch) -> None:
    _wire_heloc(monkeypatch, _heloc(), None)
    out = await accounts.get_account(7, _Session())
    assert out.credit_limit == "100000.00"
    assert out.interest_rate == "7.375"
    # The shared balance stays signed — debt is negative, exactly as a card.
    assert out.current_balance == "-42500.00"


async def test_create_heloc_persists_terms(monkeypatch) -> None:
    captured: dict = {}

    async def fake_create(_s, **kw) -> Account:
        captured.update(kw)
        return _heloc()

    monkeypatch.setattr(accounts.repo, "create_account", fake_create)
    await accounts.create_account(
        AccountCreate(
            name="Line", kind="heloc", credit_limit="100000", interest_rate="7.375"
        ),
        _Session(),
    )
    assert captured["credit_limit"] == Decimal("100000")
    assert captured["interest_rate"] == Decimal("7.375")
    # A HELOC is not a credit card: it gets no statement-cycle defaults.
    assert captured["statement_close_day"] is None
    assert captured["payment_due_day"] is None


async def test_update_account_coerces_and_clears_heloc_terms(monkeypatch) -> None:
    account = _heloc()
    captured: dict = {}

    async def fake_get(_s, _account_id) -> Account:
        return account

    async def fake_update(_s, acct, updates) -> Account:
        captured.update(updates)
        return acct

    async def fake_balance(_s, _account_id) -> Decimal:
        return Decimal("-42500.00")

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    monkeypatch.setattr(accounts.repo, "update_account", fake_update)
    monkeypatch.setattr(accounts.repo, "account_balance", fake_balance)

    await accounts.update_account(
        7, AccountUpdate(credit_limit="120000.00", interest_rate=None), _Session()
    )
    assert captured["credit_limit"] == Decimal("120000.00")
    # An explicit null clears the term rather than being ignored.
    assert captured["interest_rate"] is None


async def test_heloc_detail_separates_ledger_derivations_from_lender_facts(
    monkeypatch,
) -> None:
    snapshot = _snapshot()
    _wire_heloc(monkeypatch, _heloc(), snapshot)

    detail = await accounts.get_heloc_detail(7, _Session())
    # Ledger + derivations.
    assert detail.derived.balance == "-42500.00"
    assert detail.derived.amount_owed == "42500.00"
    assert detail.derived.account_credit == "0.00"
    assert detail.derived.available_credit == "57500.00"
    assert detail.derived.utilization_percent == "42.500"
    # Lender-reported facts, dated and labelled as such.
    assert detail.snapshot is not None
    assert detail.snapshot.source == "lender_reported"
    assert detail.snapshot.amount_due == "412.18"
    assert detail.snapshot.as_of == snapshot.as_of
    assert detail.snapshot_stale is False
    assert detail.stale_after_days == SNAPSHOT_STALE_AFTER_DAYS


async def test_heloc_detail_without_a_snapshot_reports_absence(monkeypatch) -> None:
    """A missing lender report is absent, never a zero-filled placeholder — and
    it does not suppress the transaction-derived balance."""
    _wire_heloc(monkeypatch, _heloc(), None)
    detail = await accounts.get_heloc_detail(7, _Session())
    assert detail.snapshot is None
    assert detail.snapshot_stale is False
    assert detail.derived.amount_owed == "42500.00"


async def test_heloc_detail_marks_a_stale_snapshot(monkeypatch) -> None:
    stale = _snapshot(
        as_of=clock.today() - timedelta(days=SNAPSHOT_STALE_AFTER_DAYS + 1)
    )
    _wire_heloc(monkeypatch, _heloc(), stale)
    detail = await accounts.get_heloc_detail(7, _Session())
    assert detail.snapshot_stale is True
    # Stale lender figures never suppress the current derived balance.
    assert detail.derived.available_credit == "57500.00"


async def test_heloc_detail_without_a_credit_limit_omits_availability(
    monkeypatch,
) -> None:
    _wire_heloc(monkeypatch, _heloc(credit_limit=None), None)
    detail = await accounts.get_heloc_detail(7, _Session())
    assert detail.derived.available_credit is None
    assert detail.derived.utilization_percent is None
    assert detail.derived.amount_owed == "42500.00"


async def test_heloc_detail_reports_an_overpayment_as_an_account_credit(
    monkeypatch,
) -> None:
    _wire_heloc(monkeypatch, _heloc(), None, balance="250.00")
    detail = await accounts.get_heloc_detail(7, _Session())
    assert detail.derived.balance == "250.00"
    assert detail.derived.amount_owed == "0.00"
    assert detail.derived.account_credit == "250.00"


async def test_heloc_routes_reject_a_non_heloc_account(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account:
        return _account("credit")

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    with pytest.raises(HTTPException) as exc:
        await accounts.get_heloc_detail(1, _Session())
    assert exc.value.status_code == 400


async def test_heloc_routes_404_on_a_missing_account(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> None:
        return None

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    with pytest.raises(HTTPException) as exc:
        await accounts.get_heloc_detail(1, _Session())
    assert exc.value.status_code == 404


async def test_create_snapshot_appends_and_updates_terms(monkeypatch) -> None:
    account = _heloc(credit_limit="90000", interest_rate="6.5")
    term_updates: dict = {}
    created: dict = {}

    async def fake_get(_s, _account_id) -> Account:
        return account

    async def fake_update(_s, acct, updates) -> Account:
        term_updates.update(updates)
        return acct

    async def fake_create(_s, **kw) -> HelocSnapshot:
        created.update(kw)
        return _snapshot(
            **{k: v for k, v in kw.items() if k != "account_id"},
            account_id=kw["account_id"],
        )

    async def fake_balance(_s, _account_id) -> Decimal:
        return Decimal("-42500.00")

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    monkeypatch.setattr(accounts.repo, "update_account", fake_update)
    monkeypatch.setattr(accounts.repo, "create_heloc_snapshot", fake_create)
    monkeypatch.setattr(accounts.repo, "account_balance", fake_balance)

    session = _Session()
    detail = await accounts.create_heloc_snapshot(
        7,
        HelocSnapshotSubmit(
            as_of=date(2026, 8, 20),
            credit_limit="100000",
            interest_rate="7.375",
            amount_due="412.18",
            payoff_through_date=date(1900, 1, 1),
            late_fees="0",
        ),
        session,
    )
    assert term_updates == {
        "credit_limit": Decimal("100000"),
        "interest_rate": Decimal("7.375"),
    }
    assert created["amount_due"] == Decimal("412.18")
    # A genuine zero is stored as zero, not conflated with "not reported".
    assert created["late_fees"] == Decimal("0")
    # The sentinel payoff date never becomes a real obligation.
    assert created["payoff_through_date"] is None
    assert created["payoff_amount"] is None
    assert session.commits == 1
    assert detail.snapshot is not None
    assert detail.snapshot.source == "lender_reported"


async def test_create_snapshot_leaves_unsent_terms_alone(monkeypatch) -> None:
    account = _heloc()
    touched: list[dict] = []

    async def fake_get(_s, _account_id) -> Account:
        return account

    async def fake_update(_s, acct, updates) -> Account:
        touched.append(updates)
        return acct

    async def fake_create(_s, **kw) -> HelocSnapshot:
        return _snapshot(as_of=kw["as_of"])

    async def fake_balance(_s, _account_id) -> Decimal:
        return Decimal("-42500.00")

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    monkeypatch.setattr(accounts.repo, "update_account", fake_update)
    monkeypatch.setattr(accounts.repo, "create_heloc_snapshot", fake_create)
    monkeypatch.setattr(accounts.repo, "account_balance", fake_balance)

    await accounts.create_heloc_snapshot(
        7, HelocSnapshotSubmit(as_of=date(2026, 8, 20)), _Session()
    )
    assert touched == []
    assert account.credit_limit == Decimal("100000.00")


async def test_list_snapshots_returns_history_newest_first(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account:
        return _heloc()

    async def fake_list(_s, _account_id) -> list[HelocSnapshot]:
        return [
            _snapshot(id=2, as_of=date(2026, 8, 20)),
            _snapshot(id=1, as_of=date(2026, 7, 20)),
        ]

    monkeypatch.setattr(accounts.repo, "get_account", fake_get)
    monkeypatch.setattr(accounts.repo, "list_heloc_snapshots", fake_list)

    out = await accounts.list_heloc_snapshots(7, _Session())
    assert [s.as_of for s in out] == [date(2026, 8, 20), date(2026, 7, 20)]
    assert all(s.source == "lender_reported" for s in out)
