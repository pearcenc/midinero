"""DB-free unit tests for the ledger API router (direct handler calls)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException

from app.api import ledger as ledger_api
from app.models import (
    Account,
    AccountKind,
    EntryKind,
    EntrySource,
    Label,
    LedgerEntry,
)
from app.repositories import LedgerPage
from app.schemas import LedgerCreateRequest, LedgerUpdateRequest


@pytest.fixture(autouse=True)
def _no_enrichment(monkeypatch) -> None:
    """Every entry has no enrichment by default (batched lookups return empty).

    The response builder now reads the batched ``get_overrides`` /
    ``list_entry_labels_many`` / ``reconciliations_for_entries`` /
    ``manual_matches_for_entries`` / ``get_transfers_for_entries`` maps; the
    DB-free ``_Session`` stub cannot serve queries, so default them all to empty.
    """

    async def fake_overrides(_s, _ids):
        return {}

    async def fake_labels_many(_s, _ids):
        return {}

    async def fake_recons(_s, _ids):
        return {}

    async def fake_manual_many(_s, _ids):
        return {}

    async def fake_transfers(_s, _ids):
        return {}

    monkeypatch.setattr(ledger_api.repo, "get_overrides", fake_overrides)
    monkeypatch.setattr(ledger_api.repo, "list_entry_labels_many", fake_labels_many)
    monkeypatch.setattr(ledger_api.services, "reconciliations_for_entries", fake_recons)
    monkeypatch.setattr(
        ledger_api.services, "manual_matches_for_entries", fake_manual_many
    )
    monkeypatch.setattr(ledger_api.repo, "get_transfers_for_entries", fake_transfers)


class _Session:
    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1

    async def flush(self) -> None:
        pass


class _Override:
    """Shape-alike of LedgerImportOverride for the response builder."""

    def __init__(self, **kw) -> None:
        self.original_amount = kw.get("original_amount", Decimal("-5.00"))
        self.original_date = kw.get("original_date", date(2026, 1, 1))
        self.original_payee = kw.get("original_payee", "Orig")
        self.original_memo = kw.get("original_memo")
        self.original_check_num = kw.get("original_check_num")
        self.original_fitid = kw.get("original_fitid", "f-1")


def _account() -> Account:
    return Account(id=1, name="A", kind=AccountKind.CHECKING, institution_name=None)


def _entry(i: int = 1, amount: str = "10.00") -> LedgerEntry:
    return LedgerEntry(
        id=i,
        account_id=1,
        date=date(2026, 1, i),
        amount=Decimal(amount),
        payee=f"P{i}",
        memo=None,
        check_num=None,
        kind=EntryKind.MANUAL,
        source=EntrySource.MANUAL,
    )


async def test_ledger_page(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account:
        return _account()

    async def fake_page(
        _s, _account_id, _limit, *, after=None, before=None
    ) -> LedgerPage:
        return LedgerPage(
            entries=[_entry(1, "10.00"), _entry(2, "-3.00")],
            balance_before=Decimal("5.00"),
            has_older=False,
            has_newer=False,
        )

    async def fake_override(_s, _entry_id):
        return None

    monkeypatch.setattr(ledger_api.repo, "get_account", fake_get)
    monkeypatch.setattr(ledger_api.repo, "ledger_page", fake_page)
    monkeypatch.setattr(ledger_api.repo, "get_override", fake_override)

    async def fake_labels_many(_s, ids):
        assert ids == [1, 2]
        return {1: Label(id=4, name="Food", color="#2563eb", spending_visible=True)}

    monkeypatch.setattr(ledger_api.repo, "list_entry_labels_many", fake_labels_many)

    out = await ledger_api.ledger_page(1, _Session())
    assert [e.running_balance for e in out.entries] == ["15.00", "12.00"]
    assert out.balance_before == "5.00"
    # One label per entry, or none (#0304).
    assert out.entries[0].label is not None
    assert out.entries[0].label.name == "Food"
    assert out.entries[1].label is None
    assert out.prev_cursor is None
    assert out.next_cursor is None


async def test_ledger_page_sets_both_cursors(monkeypatch) -> None:
    """A window with rows both older and newer exposes both key-set cursors."""

    async def fake_get(_s, _account_id) -> Account:
        return _account()

    async def fake_page(
        _s, _account_id, _limit, *, after=None, before=None
    ) -> LedgerPage:
        return LedgerPage(
            entries=[_entry(2, "7.00")],
            balance_before=Decimal("0"),
            has_older=True,
            has_newer=True,
        )

    async def fake_override(_s, _entry_id):
        return None

    monkeypatch.setattr(ledger_api.repo, "get_account", fake_get)
    monkeypatch.setattr(ledger_api.repo, "ledger_page", fake_page)
    monkeypatch.setattr(ledger_api.repo, "get_override", fake_override)

    out = await ledger_api.ledger_page(1, _Session(), limit=1)
    assert out.prev_cursor == "2026-01-02:2"
    assert out.next_cursor == "2026-01-02:2"


async def test_ledger_page_sets_prev_cursor_only(monkeypatch) -> None:
    """A tail window with more older rows exposes only ``prev_cursor``."""

    async def fake_get(_s, _account_id) -> Account:
        return _account()

    async def fake_page(
        _s, _account_id, _limit, *, after=None, before=None
    ) -> LedgerPage:
        return LedgerPage(
            entries=[_entry(3, "7.00")],
            balance_before=Decimal("0"),
            has_older=True,
            has_newer=False,
        )

    async def fake_override(_s, _entry_id):
        return None

    monkeypatch.setattr(ledger_api.repo, "get_account", fake_get)
    monkeypatch.setattr(ledger_api.repo, "ledger_page", fake_page)
    monkeypatch.setattr(ledger_api.repo, "get_override", fake_override)

    out = await ledger_api.ledger_page(1, _Session(), limit=1)
    assert out.prev_cursor == "2026-01-03:3"
    assert out.next_cursor is None


async def test_ledger_page_404(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account | None:
        return None

    monkeypatch.setattr(ledger_api.repo, "get_account", fake_get)
    with pytest.raises(HTTPException) as exc:
        await ledger_api.ledger_page(1, _Session())
    assert exc.value.status_code == 404


async def test_create_ledger(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account:
        return _account()

    async def fake_create(_s, _account_id, edit, **kw) -> LedgerEntry:
        return _entry(3, "20.00")

    async def fake_balance_through(_s, _account_id, _date, _id) -> Decimal:
        return Decimal("20.00")

    async def fake_override(_s, _entry_id):
        return None

    monkeypatch.setattr(ledger_api.repo, "get_account", fake_get)
    monkeypatch.setattr(ledger_api.services, "create_ledger_entry", fake_create)
    monkeypatch.setattr(ledger_api.repo, "balance_through", fake_balance_through)
    monkeypatch.setattr(ledger_api.repo, "get_override", fake_override)

    out = await ledger_api.create_ledger(
        1,
        LedgerCreateRequest(date=date(2026, 1, 3), amount="20.00", payee="P3"),
        _Session(),
    )
    assert out.amount == "20.00"
    assert out.running_balance == "20.00"
    assert out.status == "manual"


async def _savings_account() -> Account:
    return Account(id=2, name="To", kind=AccountKind.SAVINGS, institution_name=None)


async def test_create_ledger_transfer_forks_to_service(monkeypatch) -> None:
    """Creating a transfer routes kind + To account into the service."""
    seen: dict = {}

    async def fake_get(_s, account_id) -> Account:
        if account_id == 1:
            return _account()
        assert account_id == 2
        return await _savings_account()

    async def fake_create(_s, account_id, edit, **kw) -> LedgerEntry:
        seen["kind"] = kw["kind"]
        seen["to_account_id"] = kw["to_account_id"]
        return _entry(9, "-40.00")

    async def fake_balance(_s, _a, _d, _i) -> Decimal:
        return Decimal("-40.00")

    async def fake_override(_s, _entry_id):
        return None

    monkeypatch.setattr(ledger_api.repo, "get_account", fake_get)
    monkeypatch.setattr(ledger_api.services, "create_ledger_entry", fake_create)
    monkeypatch.setattr(ledger_api.repo, "balance_through", fake_balance)
    monkeypatch.setattr(ledger_api.repo, "get_override", fake_override)

    out = await ledger_api.create_ledger(
        1,
        LedgerCreateRequest(
            date=date(2026, 1, 3),
            amount="40.00",
            payee=None,
            kind=EntryKind.TRANSFER,
            to_account_id=2,
        ),
        _Session(),
    )
    assert seen["kind"] == EntryKind.TRANSFER
    assert seen["to_account_id"] == 2
    assert out.amount == "-40.00"


async def test_create_ledger_transfer_rejects_equal_account(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account:
        return _account()

    monkeypatch.setattr(ledger_api.repo, "get_account", fake_get)
    with pytest.raises(HTTPException) as exc:
        await ledger_api.create_ledger(
            1,
            LedgerCreateRequest(
                date=date(2026, 1, 3),
                amount="10.00",
                payee=None,
                kind=EntryKind.TRANSFER,
                to_account_id=1,
            ),
            _Session(),
        )
    assert exc.value.status_code == 400


async def test_create_ledger_transfer_requires_to(monkeypatch) -> None:
    async def fake_get(_s, _account_id) -> Account:
        return _account()

    monkeypatch.setattr(ledger_api.repo, "get_account", fake_get)
    with pytest.raises(HTTPException) as exc:
        await ledger_api.create_ledger(
            1,
            LedgerCreateRequest(
                date=date(2026, 1, 3),
                amount="10.00",
                payee=None,
                kind=EntryKind.TRANSFER,
                to_account_id=None,
            ),
            _Session(),
        )
    assert exc.value.status_code == 400


async def test_create_ledger_transfer_to_account_missing_404(monkeypatch) -> None:
    async def fake_get(_s, account_id) -> Account | None:
        return _account() if account_id == 1 else None

    monkeypatch.setattr(ledger_api.repo, "get_account", fake_get)
    with pytest.raises(HTTPException) as exc:
        await ledger_api.create_ledger(
            1,
            LedgerCreateRequest(
                date=date(2026, 1, 3),
                amount="10.00",
                payee=None,
                kind=EntryKind.TRANSFER,
                to_account_id=99,
            ),
            _Session(),
        )
    assert exc.value.status_code == 404


async def test_entry_out_renders_transfer(monkeypatch) -> None:
    entry = _entry(1, "-40.00")
    entry.kind = EntryKind.TRANSFER

    class _T:
        def __init__(self):
            self.id = 3
            self.from_entry_id = 1
            self.to_entry_id = 2

    from_leg = _entry(1, "-40.00")
    from_leg.account_id = 1
    to_leg = _entry(2, "40.00")
    to_leg.account_id = 2

    async def fake_transfers_many(_s, _entry_ids):
        return {1: [_T()]}

    async def fake_get_entries(_s, entry_ids):
        return {e.id: e for e in (from_leg, to_leg)}

    monkeypatch.setattr(
        ledger_api.repo, "get_transfers_for_entries", fake_transfers_many
    )
    monkeypatch.setattr(ledger_api.repo, "get_ledger_entries", fake_get_entries)

    out = await ledger_api._entry_out(_Session(), entry, Decimal("-40.00"))
    assert out.kind == "transfer"
    assert out.transfer is not None
    assert out.transfer.id == 3
    assert out.transfer.from_account_id == 1
    assert out.transfer.to_account_id == 2
    assert out.transfer.from_entry_id == 1
    assert out.transfer.to_entry_id == 2


async def test_update_ledger(monkeypatch) -> None:
    async def fake_get_entry(_s, _entry_id) -> LedgerEntry:
        return _entry(1, "10.00")

    async def fake_update(_s, entry, edits):
        entry.payee = "Changed"
        return entry

    async def fake_balance_through(_s, _account_id, _date, _id) -> Decimal:
        return Decimal("10.00")

    async def fake_override(_s, _entry_id):
        return None

    monkeypatch.setattr(ledger_api.repo, "get_ledger_entry", fake_get_entry)
    monkeypatch.setattr(ledger_api.services, "update_ledger_entry", fake_update)
    monkeypatch.setattr(ledger_api.repo, "balance_through", fake_balance_through)
    monkeypatch.setattr(ledger_api.repo, "get_override", fake_override)

    out = await ledger_api.update_ledger(
        1, 1, LedgerUpdateRequest(payee="Changed"), _Session()
    )
    assert out.payee == "Changed"


async def test_update_ledger_404(monkeypatch) -> None:
    async def fake_get_entry(_s, _entry_id) -> LedgerEntry | None:
        return None

    monkeypatch.setattr(ledger_api.repo, "get_ledger_entry", fake_get_entry)
    with pytest.raises(HTTPException) as exc:
        await ledger_api.update_ledger(1, 99, LedgerUpdateRequest(), _Session())
    assert exc.value.status_code == 404


async def test_delete_ledger(monkeypatch) -> None:
    deleted = []

    async def fake_get_entry(_s, _entry_id) -> LedgerEntry:
        return _entry(1)

    async def fake_delete(_s, entry) -> None:
        deleted.append(entry)

    async def no_reconciliation(_s, _entry_id) -> None:
        return None

    monkeypatch.setattr(ledger_api.repo, "get_ledger_entry", fake_get_entry)
    monkeypatch.setattr(ledger_api.repo, "delete_ledger_entry", fake_delete)
    monkeypatch.setattr(
        ledger_api.repo, "get_current_reconciliation", no_reconciliation
    )
    session = _Session()

    await ledger_api.delete_ledger(1, 1, session)
    assert len(deleted) == 1
    assert session.commits == 1


async def test_delete_ledger_404(monkeypatch) -> None:
    async def fake_get_entry(_s, _entry_id) -> LedgerEntry | None:
        return None

    monkeypatch.setattr(ledger_api.repo, "get_ledger_entry", fake_get_entry)
    with pytest.raises(HTTPException) as exc:
        await ledger_api.delete_ledger(1, 99, _Session())
    assert exc.value.status_code == 404


async def test_entry_out_imported_edited(monkeypatch) -> None:
    entry = LedgerEntry(
        id=7,
        account_id=1,
        date=date(2026, 1, 1),
        amount=Decimal("-9.00"),
        payee="Edited",
        kind=EntryKind.MANUAL,
        source=EntrySource.IMPORTED,
        fitid="f-9",
    )

    override = _Override(
        original_amount=Decimal("-5.00"),
        original_date=date(2026, 1, 1),
        original_payee="Orig Payee",
        original_memo="m",
        original_check_num="12",
        original_fitid="f-9",
    )

    async def fake_overrides(_s, _ids):
        return {7: override}

    monkeypatch.setattr(ledger_api.repo, "get_overrides", fake_overrides)
    out = await ledger_api._entry_out(_Session(), entry, Decimal("-9.00"))
    assert out.status == "imported_edited"
    assert out.original_amount == "-5.00"
    assert out.original_payee == "Orig Payee"
    assert out.original_fitid == "f-9"
    assert out.original_memo == "m"
    assert out.original_check_num == "12"


async def test_entry_out_money_imported_status(monkeypatch) -> None:
    """An unedited Money-imported row keeps its distinct money status/source."""
    entry = LedgerEntry(
        id=8,
        account_id=1,
        date=date(2026, 1, 1),
        amount=Decimal("-9.00"),
        payee="Money Row",
        kind=EntryKind.MANUAL,
        source=EntrySource.MONEY_IMPORTED,
        fitid="mny:1",
    )

    async def fake_override(_s, _entry_id):
        return None

    monkeypatch.setattr(ledger_api.repo, "get_override", fake_override)
    out = await ledger_api._entry_out(_Session(), entry, Decimal("-9.00"))
    assert out.source == "money_imported"
    assert out.status == "money_imported"
    assert out.original_amount is None


async def test_entry_out_money_imported_edited_surfaces_originals(monkeypatch) -> None:
    """An edited Money row surfaces the edited status AND its originals."""
    entry = LedgerEntry(
        id=9,
        account_id=1,
        date=date(2026, 1, 1),
        amount=Decimal("-9.00"),
        payee="Edited",
        kind=EntryKind.MANUAL,
        source=EntrySource.MONEY_IMPORTED,
        fitid="mny:1",
    )

    override = _Override(
        original_amount=Decimal("-5.00"),
        original_payee="Orig Money",
        original_fitid="mny:1",
    )

    async def fake_overrides(_s, _ids):
        return {9: override}

    monkeypatch.setattr(ledger_api.repo, "get_overrides", fake_overrides)
    out = await ledger_api._entry_out(_Session(), entry, Decimal("-9.00"))
    # The underlying source stays money_imported (never becomes imported).
    assert out.source == "money_imported"
    assert out.status == "money_imported_edited"
    assert out.original_amount == "-5.00"
    assert out.original_payee == "Orig Money"
    assert out.original_fitid == "mny:1"


# ---- reconciliation rendering + endpoints (Phase 6) -------------------------


class _Link:
    """Shape-alike of ``LedgerOccurrenceLink`` for the response builder."""

    def __init__(self) -> None:
        self.id = 5
        self.status = type("S", (), {"value": "proposed"})()
        self.source = type("S", (), {"value": "auto"})()


def _make_reconcile_ctx() -> tuple:
    """A fake (link, occurrence, item, payee) tuple for the response builder."""

    class _O:
        def __init__(self):
            self.id = 9
            self.due_date = date(2026, 8, 15)
            self.scheduled_amount = Decimal("1000.00")

    class _I:
        def __init__(self):
            self.id = 3
            self.kind = type("K", (), {"value": "bill"})()

    class _P:
        def __init__(self):
            self.name = "Rent Co"

    return _Link(), _O(), _I(), _P()


async def test_entry_out_renders_reconciliation_link(monkeypatch) -> None:
    from app.schemas import ReconciliationOut

    entry = _entry(1, "-30.00")
    rec = ReconciliationOut(
        link_id=5,
        status="proposed",
        source="auto",
        occurrence_id=9,
        due_date=date(2026, 8, 15),
        scheduled_amount="1000.00",
        item_id=3,
        series_payee="Rent Co",
        kind="bill",
    )

    async def fake_recons(_s, _entry_ids):
        return {1: rec}

    monkeypatch.setattr(ledger_api.services, "reconciliations_for_entries", fake_recons)
    out = await ledger_api._entry_out(_Session(), entry, Decimal("-30.00"))
    assert out.reconciliation is not None
    assert out.reconciliation.status == "proposed"
    assert out.reconciliation.series_payee == "Rent Co"
    assert out.reconciliation.occurrence_id == 9
    assert out.reconciliation.scheduled_amount == "1000.00"


async def test_entry_out_no_link_is_none(monkeypatch) -> None:
    async def fake_override(_s, _entry_id):
        return None

    monkeypatch.setattr(ledger_api.repo, "get_override", fake_override)
    out = await ledger_api._entry_out(_Session(), _entry(1), Decimal("-30.00"))
    assert out.reconciliation is None


async def test_accept_endpoint_happy_path(monkeypatch) -> None:
    async def fake_get_entry(_s, _entry_id) -> LedgerEntry:
        return _entry(1)

    async def fake_accept(_s, entry):
        return entry

    async def fake_balance(_s, _a, _d, _i) -> Decimal:
        return Decimal("10.00")

    async def fake_override(_s, _entry_id):
        return None

    monkeypatch.setattr(ledger_api.repo, "get_ledger_entry", fake_get_entry)
    monkeypatch.setattr(ledger_api.services, "accept_occurrence_link", fake_accept)
    monkeypatch.setattr(ledger_api.repo, "balance_through", fake_balance)
    monkeypatch.setattr(ledger_api.repo, "get_override", fake_override)

    out = await ledger_api.accept_reconciliation(1, 1, _Session())
    assert out.payee == "P1"


async def test_accept_endpoint_value_error_is_400(monkeypatch) -> None:
    async def fake_get_entry(_s, _entry_id) -> LedgerEntry:
        return _entry(1)

    async def fake_accept(_s, entry):
        raise ValueError("only a proposed link can be accepted")

    monkeypatch.setattr(ledger_api.repo, "get_ledger_entry", fake_get_entry)
    monkeypatch.setattr(ledger_api.services, "accept_occurrence_link", fake_accept)
    with pytest.raises(HTTPException) as exc:
        await ledger_api.accept_reconciliation(1, 1, _Session())
    assert exc.value.status_code == 400


async def test_match_endpoint_lookup_error_is_404(monkeypatch) -> None:
    async def fake_get_entry(_s, _entry_id) -> LedgerEntry:
        return _entry(1)

    async def fake_match(_s, entry, item_id):
        raise LookupError("recurring item not found")

    monkeypatch.setattr(ledger_api.repo, "get_ledger_entry", fake_get_entry)
    monkeypatch.setattr(ledger_api.services, "match_entry_to_series", fake_match)
    with pytest.raises(HTTPException) as exc:
        await ledger_api.match_reconciliation(
            1, 1, type("B", (), {"item_id": 3})(), _Session()
        )
    assert exc.value.status_code == 404


async def test_reconcile_endpoints_404_when_entry_missing(monkeypatch) -> None:
    async def fake_get_entry(_s, _entry_id) -> LedgerEntry | None:
        return None

    monkeypatch.setattr(ledger_api.repo, "get_ledger_entry", fake_get_entry)
    for name in (
        ledger_api.accept_reconciliation,
        ledger_api.reject_reconciliation,
    ):
        with pytest.raises(HTTPException) as exc:
            await name(1, 99, _Session())
        assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        await ledger_api.match_reconciliation(
            1, 99, type("B", (), {"item_id": 3})(), _Session()
        )
    assert exc.value.status_code == 404


async def test_reconcile_endpoints_reject_wrong_account(monkeypatch) -> None:
    entry = _entry(1)
    entry.account_id = 999

    async def fake_get_entry(_s, _entry_id) -> LedgerEntry:
        return entry

    monkeypatch.setattr(ledger_api.repo, "get_ledger_entry", fake_get_entry)
    with pytest.raises(HTTPException) as exc:
        await ledger_api.accept_reconciliation(1, 1, _Session())
    assert exc.value.status_code == 404
