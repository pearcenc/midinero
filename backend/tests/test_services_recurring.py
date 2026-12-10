"""DB-free unit tests for the recurring/payee/label service layer.

These exercise the validation branches (bank-only, positive amount, unknown
frequency, missing payee/account) and the update sync logic without a database,
by monkeypatching repository call sites on ``app.services.repo``.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

import app.services as services
from app.models import (
    Account,
    AccountKind,
    Label,
    LedgerEntry,
    OccurrenceStatus,
    Payee,
    RecurringItem,
    RecurringKind,
    RecurringOccurrence,
)

pytestmark = pytest.mark.usefixtures("no_overrides")


class _Session:
    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1

    async def flush(self) -> None:
        pass


def _account(kind: AccountKind = AccountKind.CHECKING, account_id: int = 1) -> Account:
    return Account(
        id=account_id,
        name="Bank",
        kind=kind,
        institution_name=None,
        opening_balance=Decimal("0"),
    )


def _payee(payee_id: int = 1) -> Payee:
    return Payee(id=payee_id, name="Acme")


def _item(item_id: int = 1) -> RecurringItem:
    return RecurringItem(
        id=item_id,
        kind=RecurringKind.BILL,
        payee_id=1,
        account_id=1,
        amount=Decimal("10.00"),
        frequency="monthly",
        next_date=date(2026, 2, 15),
        remaining_count=None,
        memo=None,
        active=True,
    )


async def test_create_recurring_happy_path(monkeypatch) -> None:
    created_occurrences = []

    async def fake_get_account(_s, _account_id) -> Account:
        return _account()

    async def fake_get_payee(_s, _payee_id) -> Payee:
        return _payee()

    async def fake_create_recurring(_s, **kw):
        return _item(5)

    async def fake_create_occurrence(_s, **kw):
        created_occurrences.append(kw)
        return RecurringOccurrence(**{k: v for k, v in kw.items() if k != "item_id"})

    monkeypatch.setattr(services.repo, "get_account", fake_get_account)
    monkeypatch.setattr(services.repo, "get_payee", fake_get_payee)
    monkeypatch.setattr(services.repo, "create_recurring", fake_create_recurring)
    monkeypatch.setattr(services.repo, "create_occurrence", fake_create_occurrence)

    session = _Session()
    item = await services.create_recurring(
        session,
        kind="bill",
        payee_id=1,
        account_id=1,
        amount="10.00",
        frequency="monthly",
        next_date=date(2026, 2, 15),
        remaining_count=None,
        memo="hi",
    )
    assert item.id == 5
    # The current (seq 0) occurrence is materialized at the series' next date.
    assert created_occurrences[0]["seq"] == 0
    assert created_occurrences[0]["due_date"] == date(2026, 2, 15)
    # A pending occurrence carries no copy of the series amount (#0318).
    assert "scheduled_amount" not in created_occurrences[0]
    assert session.commits == 1


async def test_create_recurring_non_positive_amount(monkeypatch) -> None:
    async def fake_get_account(_s, _account_id) -> Account:
        return _account()

    async def fake_get_payee(_s, _payee_id) -> Payee:
        return _payee()

    monkeypatch.setattr(services.repo, "get_account", fake_get_account)
    monkeypatch.setattr(services.repo, "get_payee", fake_get_payee)

    with pytest.raises(ValueError):
        await services.create_recurring(
            _Session(),
            kind="bill",
            payee_id=1,
            account_id=1,
            amount="0.00",
            frequency="monthly",
            next_date=date(2026, 2, 15),
            remaining_count=None,
            memo=None,
        )


async def test_create_recurring_bad_frequency(monkeypatch) -> None:
    with pytest.raises(ValueError):
        await services.create_recurring(
            _Session(),
            kind="bill",
            payee_id=1,
            account_id=1,
            amount="10.00",
            frequency="nope",
            next_date=date(2026, 2, 15),
            remaining_count=None,
            memo=None,
        )


async def test_create_recurring_missing_account(monkeypatch) -> None:
    async def fake_get_account(_s, _account_id) -> Account | None:
        return None

    monkeypatch.setattr(services.repo, "get_account", fake_get_account)
    with pytest.raises(LookupError):
        await services.create_recurring(
            _Session(),
            kind="bill",
            payee_id=1,
            account_id=99,
            amount="10.00",
            frequency="monthly",
            next_date=date(2026, 2, 15),
            remaining_count=None,
            memo=None,
        )


async def test_create_recurring_credit_account_rejected(monkeypatch) -> None:
    async def fake_get_account(_s, _account_id) -> Account:
        return _account(AccountKind.CREDIT)

    monkeypatch.setattr(services.repo, "get_account", fake_get_account)
    with pytest.raises(ValueError):
        await services.create_recurring(
            _Session(),
            kind="bill",
            payee_id=1,
            account_id=1,
            amount="10.00",
            frequency="monthly",
            next_date=date(2026, 2, 15),
            remaining_count=None,
            memo=None,
        )


async def test_create_recurring_missing_payee(monkeypatch) -> None:
    async def fake_get_account(_s, _account_id) -> Account:
        return _account()

    async def fake_get_payee(_s, _payee_id) -> Payee | None:
        return None

    monkeypatch.setattr(services.repo, "get_account", fake_get_account)
    monkeypatch.setattr(services.repo, "get_payee", fake_get_payee)
    with pytest.raises(LookupError):
        await services.create_recurring(
            _Session(),
            kind="bill",
            payee_id=99,
            account_id=1,
            amount="10.00",
            frequency="monthly",
            next_date=date(2026, 2, 15),
            remaining_count=None,
            memo=None,
        )


async def test_update_recurring_edits_all_fields(monkeypatch) -> None:
    async def fake_get_payee(_s, _payee_id) -> Payee:
        return _payee(2)

    async def fake_get_account(_s, _account_id) -> Account:
        return _account(account_id=2)

    async def fake_pending(_s, _item_id) -> RecurringOccurrence:
        return RecurringOccurrence(
            id=1,
            item_id=1,
            seq=0,
            due_date=date(2026, 2, 15),
            scheduled_amount=None,
            status=OccurrenceStatus.PENDING,
        )

    monkeypatch.setattr(services.repo, "get_payee", fake_get_payee)
    monkeypatch.setattr(services.repo, "get_account", fake_get_account)
    monkeypatch.setattr(services.repo, "get_pending_occurrence", fake_pending)

    item = _item()
    session = _Session()
    edited = await services.update_recurring(
        session,
        item,
        {
            "kind": "deposit",
            "payee_id": 2,
            "account_id": 2,
            "amount": "20.00",
            "frequency": "weekly",
            "next_date": date(2026, 3, 1),
            "remaining_count": 4,
            "memo": "note",
            "active": False,
        },
    )
    assert edited.kind == RecurringKind.DEPOSIT
    assert edited.payee_id == 2
    assert edited.account_id == 2
    assert edited.amount == Decimal("20.00")
    assert edited.frequency == "weekly"
    assert edited.next_date == date(2026, 3, 1)
    assert edited.remaining_count == 4
    assert edited.memo == "note"
    assert edited.active is False
    assert session.commits == 1


async def test_update_recurring_syncs_pending_occurrence(monkeypatch) -> None:
    pending = RecurringOccurrence(
        id=1,
        item_id=1,
        seq=0,
        due_date=date(2026, 2, 15),
        scheduled_amount=None,
        status=OccurrenceStatus.PENDING,
    )

    async def fake_pending(_s, _item_id) -> RecurringOccurrence:
        return pending

    monkeypatch.setattr(services.repo, "get_pending_occurrence", fake_pending)

    item = _item()
    await services.update_recurring(
        _Session(),
        item,
        {"amount": "25.00", "next_date": date(2026, 4, 1)},
    )
    assert pending.due_date == date(2026, 4, 1)
    # The amount lives on the series alone; nothing is copied onto the pending
    # occurrence (#0318).
    assert pending.scheduled_amount is None
    assert item.amount == Decimal("25.00")


async def test_update_recurring_validation_errors(monkeypatch) -> None:
    async def fake_get_payee(_s, _payee_id) -> Payee | None:
        return None

    async def fake_get_account(_s, _account_id) -> Account | None:
        return None

    async def fake_pending(_s, _item_id) -> RecurringOccurrence | None:
        return None

    monkeypatch.setattr(services.repo, "get_payee", fake_get_payee)
    monkeypatch.setattr(services.repo, "get_account", fake_get_account)
    monkeypatch.setattr(services.repo, "get_pending_occurrence", fake_pending)

    with pytest.raises(LookupError):
        await services.update_recurring(_Session(), _item(), {"payee_id": 99})
    with pytest.raises(LookupError):
        await services.update_recurring(_Session(), _item(), {"account_id": 99})
    with pytest.raises(ValueError):
        await services.update_recurring(_Session(), _item(), {"frequency": "bad"})
    with pytest.raises(ValueError):
        await services.update_recurring(_Session(), _item(), {"amount": "0"})


async def test_ensure_payee_find_vs_create(monkeypatch) -> None:
    existing = _payee(1)

    async def fake_find(_s, name):
        return existing if name.lower() == "acme" else None

    async def fake_create(_s, name):
        return Payee(id=2, name=name)

    monkeypatch.setattr(services.repo, "get_payee_named", fake_find)
    monkeypatch.setattr(services.repo, "create_payee", fake_create)

    assert (await services.ensure_payee(_Session(), "Acme")).id == 1
    assert (await services.ensure_payee(_Session(), "Brand New")).id == 2


async def test_ensure_label_find_vs_create(monkeypatch) -> None:
    existing = Label(id=3, name="utilities")

    async def fake_find(_s, name):
        return existing if name.lower() == "utilities" else None

    async def fake_create(_s, name, color=None):
        return Label(id=4, name=name, color=color)

    monkeypatch.setattr(services.repo, "get_label_named", fake_find)
    monkeypatch.setattr(services.repo, "create_label", fake_create)

    assert (await services.ensure_label(_Session(), "Utilities")).id == 3
    assert (await services.ensure_label(_Session(), "Water")).id == 4


# ---- create/update with labels ------------------------------------------------


async def test_create_recurring_persists_its_label(monkeypatch) -> None:
    created: dict = {}

    async def fake_get_account(_s, _account_id) -> Account:
        return _account()

    async def fake_get_payee(_s, _payee_id) -> Payee:
        return _payee()

    async def fake_create_recurring(_s, **kw):
        return _item(5)

    async def fake_create_occurrence(_s, **kw):
        return RecurringOccurrence(**{k: v for k, v in kw.items() if k != "item_id"})

    async def fake_get_label(_s, label_id):
        created.setdefault("checked", []).append(label_id)
        return Label(id=label_id, name="t") if label_id in (1, 2) else None

    monkeypatch.setattr(services.repo, "get_account", fake_get_account)
    monkeypatch.setattr(services.repo, "get_payee", fake_get_payee)
    monkeypatch.setattr(services.repo, "create_recurring", fake_create_recurring)
    monkeypatch.setattr(services.repo, "create_occurrence", fake_create_occurrence)
    monkeypatch.setattr(services.repo, "get_label", fake_get_label)

    values = {
        "kind": "bill",
        "payee_id": 1,
        "account_id": 1,
        "amount": "10.00",
        "frequency": "monthly",
        "next_date": date(2026, 2, 15),
        "remaining_count": None,
        "memo": None,
    }
    item = await services.create_recurring(_Session(), **values, label_id=2)
    # The returned series carries its label without a reload.
    assert (item.id, item.label_id) == (5, 2)
    assert created == {"checked": [2]}

    # No label: none is looked up or set.
    created.clear()
    item = await services.create_recurring(_Session(), **values)
    assert item.label_id is None
    assert created == {}


async def test_create_recurring_missing_label_raises(monkeypatch) -> None:
    async def fake_get_account(_s, _account_id) -> Account:
        return _account()

    async def fake_get_payee(_s, _payee_id) -> Payee:
        return _payee()

    async def fake_get_label(_s, label_id):
        return None

    monkeypatch.setattr(services.repo, "get_account", fake_get_account)
    monkeypatch.setattr(services.repo, "get_payee", fake_get_payee)
    monkeypatch.setattr(services.repo, "get_label", fake_get_label)

    with pytest.raises(LookupError):
        await services.create_recurring(
            _Session(),
            kind="bill",
            payee_id=1,
            account_id=1,
            amount="10.00",
            frequency="monthly",
            next_date=date(2026, 2, 15),
            remaining_count=None,
            memo=None,
            label_id=99,
        )


async def test_update_recurring_replaces_clears_or_keeps_the_label(
    monkeypatch,
) -> None:
    async def fake_pending(_s, _item_id) -> RecurringOccurrence | None:
        return None

    async def fake_get_label(_s, label_id):
        return Label(id=label_id, name="t") if label_id in (3, 4) else None

    monkeypatch.setattr(services.repo, "get_pending_occurrence", fake_pending)
    monkeypatch.setattr(services.repo, "get_label", fake_get_label)

    item = _item()
    item.label_id = 3
    # A new id replaces the one label.
    await services.update_recurring(_Session(), item, {"label_id": 4})
    assert item.label_id == 4
    # An edit without the key leaves the label alone.
    await services.update_recurring(_Session(), item, {"memo": "x"})
    assert item.label_id == 4
    # An explicit None clears it.
    await services.update_recurring(_Session(), item, {"label_id": None})
    assert item.label_id is None
    # An unknown id is refused and changes nothing.
    with pytest.raises(LookupError):
        await services.update_recurring(_Session(), item, {"label_id": 99})
    assert item.label_id is None


async def test_update_recurring_edit_never_touches_entered_occurrences(
    monkeypatch,
) -> None:
    """Editing the label/series must never rewrite non-pending occurrences."""
    # A pending occurrence is absent -> update must not fabricate or mutate one.

    async def fake_pending(_s, _item_id) -> RecurringOccurrence | None:
        return None

    async def fake_get_label(_s, label_id):
        return Label(id=label_id, name="t")

    async def unexpected(*_args, **_kwargs):
        raise AssertionError("an edit must not write occurrences or ledger rows")

    monkeypatch.setattr(services.repo, "get_pending_occurrence", fake_pending)
    monkeypatch.setattr(services.repo, "get_label", fake_get_label)
    monkeypatch.setattr(services.repo, "set_entry_label", unexpected)
    monkeypatch.setattr(services.repo, "create_occurrence", unexpected)

    item = _item()
    await services.update_recurring(
        _Session(), item, {"label_id": 1, "amount": "33.00"}
    )
    assert item.amount == Decimal("33.00")
    assert item.label_id == 1


# ---- skip ----------------------------------------------------------------


def _occ(occ_id: int, seq: int, due: date) -> RecurringOccurrence:
    return RecurringOccurrence(
        id=occ_id,
        item_id=1,
        seq=seq,
        due_date=due,
        scheduled_amount=None,
        status=OccurrenceStatus.PENDING,
    )


async def test_skip_earliest_with_remaining_pending_keeps_pointer(
    monkeypatch,
) -> None:
    """Skipping the earliest leaves a later pending occurrence as the pointer."""
    occ0 = _occ(1, 0, date(2026, 2, 1))
    occ1 = _occ(2, 1, date(2026, 3, 1))
    created: list = []

    async def fake_pending(_s, _item_id):
        return [occ0, occ1]

    async def fake_create(_s, **kw):
        created.append(kw)

    monkeypatch.setattr(services.repo, "list_pending_occurrences", fake_pending)
    monkeypatch.setattr(services.repo, "create_occurrence", fake_create)

    item = _item()
    await services.skip_recurring(_Session(), item, "earliest", date(2026, 2, 10))
    assert occ0.status == OccurrenceStatus.SKIPPED
    assert occ1.status == OccurrenceStatus.PENDING
    assert created == []  # a pending pointer already exists
    assert item.next_date == date(2026, 3, 1)


async def test_skip_earliest_last_pending_advances(monkeypatch) -> None:
    """Skipping the sole pending occurrence materializes the next one."""
    occ0 = _occ(1, 0, date(2026, 2, 1))
    created: list = []

    async def fake_pending(_s, _item_id):
        return [occ0]

    async def fake_create(_s, **kw):
        created.append((kw["seq"], kw["due_date"], kw.get("scheduled_amount")))
        return _occ(9, kw["seq"], kw["due_date"])

    monkeypatch.setattr(services.repo, "list_pending_occurrences", fake_pending)
    monkeypatch.setattr(services.repo, "create_occurrence", fake_create)

    item = _item()  # monthly, next 2026-02-15, amount 10.00
    await services.skip_recurring(_Session(), item, "earliest", date(2026, 2, 10))
    assert occ0.status == OccurrenceStatus.SKIPPED
    # Advanced from the skipped occurrence's due (2026-02-01 monthly -> 03-01).
    assert created == [(1, date(2026, 3, 1), None)]
    # The skipped occurrence records the amount it was scheduled at.
    assert occ0.scheduled_amount == Decimal("10.00")
    assert item.next_date == date(2026, 3, 1)


async def test_skip_overdue_marks_all_past_and_advances(monkeypatch) -> None:
    occ0 = _occ(1, 0, date(2026, 1, 1))
    occ1 = _occ(2, 1, date(2026, 2, 1))
    occ2 = _occ(3, 2, date(2026, 3, 1))
    created: list = []

    async def fake_pending(_s, _item_id):
        return [o for o in [occ0, occ1, occ2] if o.status == OccurrenceStatus.PENDING]

    async def fake_create(_s, **kw):
        created.append((kw["seq"], kw["due_date"]))
        return _occ(9, kw["seq"], kw["due_date"])

    monkeypatch.setattr(services.repo, "list_pending_occurrences", fake_pending)
    monkeypatch.setattr(services.repo, "create_occurrence", fake_create)

    item = _item()
    await services.skip_recurring(_Session(), item, "overdue", date(2026, 2, 10))
    # Only the two due before today are skipped; the future one remains.
    assert occ0.status == OccurrenceStatus.SKIPPED
    assert occ1.status == OccurrenceStatus.SKIPPED
    assert occ2.status == OccurrenceStatus.PENDING
    assert created == []
    assert item.next_date == date(2026, 3, 1)


async def test_skip_overdue_all_pending_advances(monkeypatch) -> None:
    occ0 = _occ(1, 0, date(2026, 1, 1))
    occ1 = _occ(2, 1, date(2026, 2, 1))
    created: list = []
    pending = [occ0, occ1]

    async def fake_pending(_s, _item_id):
        return [o for o in pending if o.status == OccurrenceStatus.PENDING]

    async def fake_create(_s, **kw):
        created.append((kw["seq"], kw["due_date"]))
        occurrence = _occ(9, kw["seq"], kw["due_date"])
        pending.append(occurrence)
        return occurrence

    monkeypatch.setattr(services.repo, "list_pending_occurrences", fake_pending)
    monkeypatch.setattr(services.repo, "create_occurrence", fake_create)

    item = _item()
    await services.skip_recurring(_Session(), item, "overdue", date(2026, 2, 10))
    assert occ0.status == OccurrenceStatus.SKIPPED
    assert occ1.status == OccurrenceStatus.SKIPPED
    # Advanced from the last skipped (2026-02-01 monthly -> 2026-03-01).
    assert created == [(2, date(2026, 3, 1))]
    assert item.next_date == date(2026, 3, 1)


async def test_skip_overdue_with_nothing_overdue_is_noop(monkeypatch) -> None:
    occ0 = _occ(1, 0, date(2026, 3, 1))
    created: list = []

    async def fake_pending(_s, _item_id):
        return [occ0]

    async def fake_create(_s, **kw):
        created.append(kw)

    monkeypatch.setattr(services.repo, "list_pending_occurrences", fake_pending)
    monkeypatch.setattr(services.repo, "create_occurrence", fake_create)

    item = _item()
    await services.skip_recurring(_Session(), item, "overdue", date(2026, 2, 10))
    assert occ0.status == OccurrenceStatus.PENDING
    assert created == []
    assert item.next_date == date(2026, 2, 15)


async def test_skip_once_does_not_advance(monkeypatch) -> None:
    occ0 = _occ(1, 0, date(2026, 2, 1))
    created: list = []

    async def fake_pending(_s, _item_id):
        return [occ0]

    async def fake_create(_s, **kw):
        created.append(kw)
        return occ0

    monkeypatch.setattr(services.repo, "list_pending_occurrences", fake_pending)
    monkeypatch.setattr(services.repo, "create_occurrence", fake_create)

    item = _item()
    item.frequency = "once"
    await services.skip_recurring(_Session(), item, "earliest", date(2026, 2, 10))
    assert occ0.status == OccurrenceStatus.SKIPPED
    assert created == []  # a one-time series has no next occurrence
    assert item.next_date == date(2026, 2, 15)


# ---- enter (Phase 3) ---------------------------------------------------------


def _ledger(entry_id: int = 10) -> LedgerEntry:
    return LedgerEntry(
        id=entry_id,
        account_id=1,
        date=date(2026, 2, 15),
        amount=Decimal("-10.00"),
        payee="Acme",
        source="manual",
    )


async def test_enter_happy_path_links_and_advances(monkeypatch) -> None:
    """Entering writes a signed manual ledger row, marks the occurrence entered,
    records an accepted manual link, and materializes the next occurrence."""
    occ = _occ(1, 0, date(2026, 2, 1))
    created_occ: list = []
    created_entry: list[int] = []
    created_rows: list[LedgerEntry] = []
    created_link: list[tuple] = []
    labels_saved: list[int | None] = []

    async def fake_pending(_s, _item_id):
        return occ

    async def fake_account(_s, _account_id):
        return _account()

    async def fake_payee(_s, _payee_id):
        return _payee()

    async def fake_label(_s, label_id):
        return Label(id=label_id, name="t")

    async def fake_create_entry(_s, **kw):
        entry = _ledger()
        entry.amount = kw["amount"]
        entry.account_id = kw["account_id"]
        entry.date = kw["entry_date"]
        created_entry.append(kw["account_id"])
        created_rows.append(entry)
        return entry

    async def fake_link(_s, **kw):
        created_link.append((kw["source"], kw["status"]))

    async def fake_set_label(_s, entry_id, label_id):
        labels_saved.append(label_id)

    async def fake_create_occ(_s, **kw):
        created_occ.append((kw["seq"], kw["due_date"], kw.get("scheduled_amount")))
        return _occ(9, kw["seq"], kw["due_date"])

    monkeypatch.setattr(services.repo, "get_pending_occurrence", fake_pending)
    monkeypatch.setattr(services.repo, "get_account", fake_account)
    monkeypatch.setattr(services.repo, "get_payee", fake_payee)
    monkeypatch.setattr(services.repo, "create_ledger_entry", fake_create_entry)
    monkeypatch.setattr(services.repo, "create_occurrence_link", fake_link)
    monkeypatch.setattr(services.repo, "set_entry_label", fake_set_label)
    monkeypatch.setattr(services.repo, "create_occurrence", fake_create_occ)
    monkeypatch.setattr(services.repo, "get_label", fake_label)

    item = _item()  # bill, monthly, amount 10.00
    session = _Session()
    await services.enter_recurring(
        session,
        item,
        account_id=1,
        entry_date=date(2026, 1, 31),
        amount="10.00",
        payee_id=1,
        memo="memo",
        check_num="001",
        label_id=1,
    )
    # Bill is signed negative on the ledger row.
    assert created_entry == [1]
    assert _ledger().account_id == 1  # helper sanity
    # The occurrence is marked entered and pointed at the new ledger entry.
    assert occ.status == OccurrenceStatus.ENTERED
    assert occ.ledger_entry_id == 10
    # An accepted manual link was recorded.
    assert created_link == [("manual", "accepted")]
    assert created_rows[0].label_id == 1
    assert created_rows[0].amount == Decimal("-10.00")
    # The series advanced monthly from the occurrence's due (02-01 -> 03-01).
    assert created_occ == [(1, date(2026, 3, 1), None)]
    assert item.next_date == date(2026, 3, 1)
    assert session.commits == 1


async def test_enter_deposit_signed_positive(monkeypatch) -> None:
    occ = _occ(1, 0, date(2026, 2, 1))
    signed: list = []

    async def fake_pending(_s, _item_id):
        return occ

    async def fake_account(_s, _account_id):
        return _account()

    async def fake_payee(_s, _payee_id):
        return _payee()

    async def fake_create_entry(_s, **kw):
        signed.append(kw["amount"])
        entry = _ledger()
        entry.amount = kw["amount"]
        return entry

    async def fake_link(_s, **kw):
        return None

    async def fake_create_occ(_s, **kw):
        return _occ(9, kw["seq"], kw["due_date"])

    monkeypatch.setattr(services.repo, "get_pending_occurrence", fake_pending)
    monkeypatch.setattr(services.repo, "get_account", fake_account)
    monkeypatch.setattr(services.repo, "get_payee", fake_payee)
    monkeypatch.setattr(services.repo, "create_ledger_entry", fake_create_entry)
    monkeypatch.setattr(services.repo, "create_occurrence_link", fake_link)
    monkeypatch.setattr(services.repo, "create_occurrence", fake_create_occ)

    item = _item()
    item.kind = RecurringKind.DEPOSIT
    await services.enter_recurring(
        _Session(),
        item,
        account_id=1,
        entry_date=date(2026, 2, 1),
        amount="500.00",
        payee_id=1,
        memo=None,
        check_num=None,
        label_id=None,
    )
    assert signed == [Decimal("500.00")]


async def test_enter_per_occurrence_override(monkeypatch) -> None:
    """Overriding account/date/amount lands on the ledger row; series untouched."""
    occ = _occ(1, 0, date(2026, 2, 1))
    entry_kw: dict = {}

    async def fake_pending(_s, _item_id):
        return occ

    async def fake_account(_s, _account_id):
        return _account(account_id=_account_id)

    async def fake_payee(_s, _payee_id):
        return _payee()

    async def fake_create_entry(_s, **kw):
        entry_kw.update(kw)
        return _ledger()

    async def fake_link(_s, **kw):
        return None

    async def fake_create_occ(_s, **kw):
        return _occ(9, kw["seq"], kw["due_date"])

    monkeypatch.setattr(services.repo, "get_pending_occurrence", fake_pending)
    monkeypatch.setattr(services.repo, "get_account", fake_account)
    monkeypatch.setattr(services.repo, "get_payee", fake_payee)
    monkeypatch.setattr(services.repo, "create_ledger_entry", fake_create_entry)
    monkeypatch.setattr(services.repo, "create_occurrence_link", fake_link)
    monkeypatch.setattr(services.repo, "create_occurrence", fake_create_occ)

    item = _item()  # series account_id 1, amount 10.00
    await services.enter_recurring(
        _Session(),
        item,
        account_id=2,
        entry_date=date(2026, 2, 2),
        amount="99.50",
        payee_id=1,
        memo=None,
        check_num=None,
        label_id=None,
    )
    # Only the occurrence is consumed; the series' own schedule is untouched.
    assert entry_kw["account_id"] == 2
    assert entry_kw["entry_date"] == date(2026, 2, 2)
    assert entry_kw["amount"] == Decimal("-99.50")
    assert item.account_id == 1
    assert item.amount == Decimal("10.00")


async def test_enter_decrements_remaining_and_stops_at_zero(monkeypatch) -> None:
    occ = _occ(1, 0, date(2026, 2, 1))
    created_occ: list = []

    async def fake_pending(_s, _item_id):
        return occ

    async def fake_account(_s, _account_id):
        return _account()

    async def fake_payee(_s, _payee_id):
        return _payee()

    async def fake_create_entry(_s, **kw):
        return _ledger()

    async def fake_link(_s, **kw):
        return None

    async def fake_create_occ(_s, **kw):
        created_occ.append(kw["seq"])
        return _occ(9, kw["seq"], kw["due_date"])

    monkeypatch.setattr(services.repo, "get_pending_occurrence", fake_pending)
    monkeypatch.setattr(services.repo, "get_account", fake_account)
    monkeypatch.setattr(services.repo, "get_payee", fake_payee)
    monkeypatch.setattr(services.repo, "create_ledger_entry", fake_create_entry)
    monkeypatch.setattr(services.repo, "create_occurrence_link", fake_link)
    monkeypatch.setattr(services.repo, "create_occurrence", fake_create_occ)

    item = _item()
    item.remaining_count = 2
    await services.enter_recurring(
        _Session(),
        item,
        account_id=1,
        entry_date=date(2026, 2, 1),
        amount="10.00",
        payee_id=1,
        memo=None,
        check_num=None,
        label_id=None,
    )
    assert item.remaining_count == 1
    assert created_occ == [1]  # a successor still exists

    created_occ.clear()
    await services.enter_recurring(
        _Session(),
        item,
        account_id=1,
        entry_date=date(2026, 3, 1),
        amount="10.00",
        payee_id=1,
        memo=None,
        check_num=None,
        label_id=None,
    )
    assert item.remaining_count == 0
    assert created_occ == []  # series ended — no next occurrence


async def test_enter_no_pending_raises(monkeypatch) -> None:
    async def fake_pending(_s, _item_id):
        return None

    monkeypatch.setattr(services.repo, "get_pending_occurrence", fake_pending)
    with pytest.raises(ValueError):
        await services.enter_recurring(
            _Session(),
            _item(),
            account_id=1,
            entry_date=date(2026, 2, 1),
            amount="10.00",
            payee_id=1,
            memo=None,
            check_num=None,
            label_id=None,
        )


async def test_enter_validation_errors(monkeypatch) -> None:
    occ = _occ(1, 0, date(2026, 2, 1))

    async def fake_pending(_s, _item_id):
        return occ

    async def fake_account_none(_s, _account_id):
        return None

    async def fake_account_credit(_s, _account_id):
        return _account(AccountKind.CREDIT)

    async def fake_account_ok(_s, _account_id):
        return _account()

    async def fake_payee_none(_s, _payee_id):
        return None

    async def fake_payee_ok(_s, _payee_id):
        return _payee()

    async def fake_label_none(_s, label_id):
        return None

    monkeypatch.setattr(services.repo, "get_pending_occurrence", fake_pending)
    monkeypatch.setattr(services.repo, "get_account", fake_account_none)
    monkeypatch.setattr(services.repo, "get_payee", fake_payee_ok)
    with pytest.raises(LookupError):
        await services.enter_recurring(
            _Session(),
            _item(),
            account_id=99,
            entry_date=date(2026, 2, 1),
            amount="10.00",
            payee_id=1,
            memo=None,
            check_num=None,
            label_id=None,
        )

    monkeypatch.setattr(services.repo, "get_account", fake_account_credit)
    monkeypatch.setattr(services.repo, "get_payee", fake_payee_ok)
    with pytest.raises(ValueError):
        await services.enter_recurring(
            _Session(),
            _item(),
            account_id=1,
            entry_date=date(2026, 2, 1),
            amount="10.00",
            payee_id=1,
            memo=None,
            check_num=None,
            label_id=None,
        )

    monkeypatch.setattr(services.repo, "get_account", fake_account_ok)
    monkeypatch.setattr(services.repo, "get_payee", fake_payee_none)
    with pytest.raises(LookupError):
        await services.enter_recurring(
            _Session(),
            _item(),
            account_id=1,
            entry_date=date(2026, 2, 1),
            amount="10.00",
            payee_id=99,
            memo=None,
            check_num=None,
            label_id=None,
        )

    monkeypatch.setattr(services.repo, "get_payee", fake_payee_ok)
    with pytest.raises(ValueError):
        await services.enter_recurring(
            _Session(),
            _item(),
            account_id=1,
            entry_date=date(2026, 2, 1),
            amount="0.00",
            payee_id=1,
            memo=None,
            check_num=None,
            label_id=None,
        )

    monkeypatch.setattr(services.repo, "get_label", fake_label_none)
    with pytest.raises(LookupError):
        await services.enter_recurring(
            _Session(),
            _item(),
            account_id=1,
            entry_date=date(2026, 2, 1),
            amount="10.00",
            payee_id=1,
            memo=None,
            check_num=None,
            label_id=99,
        )


async def test_enter_label_defaults_to_the_series_and_can_be_overridden(
    monkeypatch,
) -> None:
    occ = _occ(1, 0, date(2026, 2, 1))
    labels_saved: list = []
    created_rows: list[LedgerEntry] = []

    async def fake_pending(_s, _item_id):
        return occ

    async def fake_account(_s, _account_id):
        return _account()

    async def fake_payee(_s, _payee_id):
        return _payee()

    async def fake_label(_s, label_id):
        return Label(id=label_id, name="t")

    async def fake_create_entry(_s, **kw):
        entry = _ledger()
        created_rows.append(entry)
        return entry

    async def fake_link(_s, **kw):
        return None

    async def fake_set_label(_s, entry_id, label_id):
        labels_saved.append(label_id)

    async def fake_create_occ(_s, **kw):
        return _occ(9, kw["seq"], kw["due_date"])

    monkeypatch.setattr(services.repo, "get_pending_occurrence", fake_pending)
    monkeypatch.setattr(services.repo, "get_account", fake_account)
    monkeypatch.setattr(services.repo, "get_payee", fake_payee)
    monkeypatch.setattr(services.repo, "get_label", fake_label)
    monkeypatch.setattr(services.repo, "create_ledger_entry", fake_create_entry)
    monkeypatch.setattr(services.repo, "create_occurrence_link", fake_link)
    monkeypatch.setattr(services.repo, "set_entry_label", fake_set_label)
    monkeypatch.setattr(services.repo, "create_occurrence", fake_create_occ)

    item = _item()
    item.label_id = 5
    values = {
        "account_id": 1,
        "entry_date": date(2026, 2, 1),
        "amount": "10.00",
        "payee_id": 1,
        "memo": None,
        "check_num": None,
    }
    # No label_id: the row takes the series label.
    await services.enter_recurring(_Session(), item, **values)
    # An id names another label for this occurrence only.
    await services.enter_recurring(_Session(), item, **values, label_id=2)
    # None leaves the row unlabelled: nothing is written.
    await services.enter_recurring(_Session(), item, **values, label_id=None)
    assert [entry.label_id for entry in created_rows] == [5, 2, None]
    assert item.label_id == 5


@pytest.mark.parametrize(
    "count, mode, asof, consumed, created_count",
    [
        (1, "earliest", date(2026, 2, 10), 1, 0),
        (3, "overdue", date(2026, 3, 10), 3, 1),
        (2, "overdue", date(2026, 3, 10), 2, 0),
        (3, "overdue", date(2025, 12, 1), 0, 0),
    ],
)
async def test_skip_consumes_each_finite_occurrence(
    monkeypatch, count, mode, asof, consumed, created_count
) -> None:
    pending = [_occ(1, 0, date(2026, 1, 1))]
    if mode == "overdue":
        pending.append(_occ(2, 1, date(2026, 2, 1)))
    created: list = []

    async def fake_pending(_s, _id):
        return [o for o in pending if o.status == OccurrenceStatus.PENDING]

    async def fake_create(_s, **kw):
        created.append(kw)
        occurrence = _occ(9, kw["seq"], kw["due_date"])
        pending.append(occurrence)
        return occurrence

    monkeypatch.setattr(services.repo, "list_pending_occurrences", fake_pending)
    monkeypatch.setattr(services.repo, "create_occurrence", fake_create)
    item = _item()
    item.remaining_count = count
    before = item.next_date
    preview = await services.preview_skip(_Session(), item, mode, asof)
    await services.skip_recurring(_Session(), item, mode, asof)
    # The approval card's preview names exactly what the skip resolves (#0451).
    assert preview == sorted(
        o.due_date for o in pending if o.status == OccurrenceStatus.SKIPPED
    )
    assert item.remaining_count == count - consumed
    assert sum(o.status == OccurrenceStatus.SKIPPED for o in pending) == consumed
    assert len(created) == created_count
    if consumed == 0:
        assert item.next_date == before
