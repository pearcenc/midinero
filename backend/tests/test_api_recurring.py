"""DB-free unit tests for the recurring/payee/label API routers and compose_series."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException, Response

from app.api import recurring as recurring_api
from app.models import (
    Label,
    OccurrenceStatus,
    RecurringItem,
    RecurringKind,
    RecurringOccurrence,
)
from app.schemas import (
    RecurringCreateRequest,
    RecurringEnterRequest,
    RecurringGridRow,
    RecurringSkipRequest,
    RecurringUpdateRequest,
)
from app.services import compose_series

pytestmark = pytest.mark.usefixtures("no_overrides")


class _Session:
    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1

    async def flush(self) -> None:
        pass


def _item(i: int = 1, *, kind: RecurringKind = RecurringKind.BILL) -> RecurringItem:
    return RecurringItem(
        id=i,
        kind=kind,
        payee_id=1,
        account_id=1,
        amount=Decimal("12.50"),
        frequency="monthly",
        next_date=date(2026, 2, 15),
        remaining_count=None,
        memo=None,
        active=True,
    )


def _occurrence(i: int = 1) -> RecurringOccurrence:
    return RecurringOccurrence(
        id=i,
        item_id=1,
        seq=0,
        due_date=date(2026, 2, 15),
        scheduled_amount=Decimal("12.50"),
        status=OccurrenceStatus.PENDING,
    )


async def _stub_load_row(monkeypatch) -> None:
    """Point the router's internal row loader at a deterministic row."""

    async def fake(_session, item) -> RecurringGridRow:
        return compose_series(
            item, "ACME", "Checking", _occurrence(), date(2026, 2, 20)
        )

    monkeypatch.setattr(recurring_api, "_load_row", fake)


async def test_list_recurring_returns_rows(monkeypatch) -> None:
    async def fake_list(_session):
        return [_item(1), _item(2)]

    monkeypatch.setattr(recurring_api.repo, "list_recurring", fake_list)
    await _stub_load_row(monkeypatch)

    rows = await recurring_api.list_recurring(_Session())
    assert [r.id for r in rows] == [1, 2]
    assert rows[0].payee == "ACME"


async def test_get_recurring_ok_and_404(monkeypatch) -> None:
    async def fake_get(_s, item_id):
        return _item(item_id) if item_id == 1 else None

    monkeypatch.setattr(recurring_api.repo, "get_recurring", fake_get)
    await _stub_load_row(monkeypatch)

    row = await recurring_api.get_recurring(1, _Session())
    assert row.id == 1

    with pytest.raises(HTTPException) as exc:
        await recurring_api.get_recurring(99, _Session())
    assert exc.value.status_code == 404


async def test_create_recurring_success(monkeypatch) -> None:
    async def fake_create(_s, **kw):
        return _item(5)

    monkeypatch.setattr(recurring_api.services, "create_recurring", fake_create)
    await _stub_load_row(monkeypatch)

    body = RecurringCreateRequest(
        kind=RecurringKind.BILL,
        payee_id=1,
        account_id=1,
        amount="12.50",
        frequency="monthly",
        next_date=date(2026, 2, 15),
    )
    row = await recurring_api.create_recurring(body, _Session())
    assert row.id == 5


async def test_create_recurring_maps_values(monkeypatch) -> None:
    captured: dict = {}

    async def fake_create(_s, **kw):
        captured.update(kw)
        return _item(9)

    monkeypatch.setattr(recurring_api.services, "create_recurring", fake_create)
    await _stub_load_row(monkeypatch)

    body = RecurringCreateRequest(
        kind=RecurringKind.DEPOSIT,
        payee_id=3,
        account_id=2,
        amount="40.00",
        frequency="weekly",
        next_date=date(2026, 3, 1),
        remaining_count=10,
        memo="checking",
    )
    await recurring_api.create_recurring(body, _Session())
    assert captured["kind"] == "deposit"
    assert captured["payee_id"] == 3
    assert captured["account_id"] == 2
    assert captured["amount"] == "40.00"
    assert captured["frequency"] == "weekly"
    assert captured["remaining_count"] == 10
    assert captured["memo"] == "checking"


async def test_create_recurring_credit_account_400(monkeypatch) -> None:
    async def fake_create(_s, **kw):
        raise ValueError("a recurring series must target a bank account")

    monkeypatch.setattr(recurring_api.services, "create_recurring", fake_create)

    body = RecurringCreateRequest(
        kind=RecurringKind.BILL,
        payee_id=1,
        account_id=1,
        amount="10.00",
        frequency="monthly",
        next_date=date(2026, 2, 15),
    )
    with pytest.raises(HTTPException) as exc:
        await recurring_api.create_recurring(body, _Session())
    assert exc.value.status_code == 400


async def test_create_recurring_missing_payee_404(monkeypatch) -> None:
    async def fake_create(_s, **kw):
        raise LookupError("payee 99 does not exist")

    monkeypatch.setattr(recurring_api.services, "create_recurring", fake_create)

    body = RecurringCreateRequest(
        kind=RecurringKind.BILL,
        payee_id=99,
        account_id=1,
        amount="10.00",
        frequency="monthly",
        next_date=date(2026, 2, 15),
    )
    with pytest.raises(HTTPException) as exc:
        await recurring_api.create_recurring(body, _Session())
    assert exc.value.status_code == 404


async def test_update_recurring_ok(monkeypatch) -> None:
    async def fake_get(_s, item_id):
        return _item(item_id) if item_id == 1 else None

    async def fake_update(_s, item, edits):
        item.amount = Decimal("20.00")
        return item

    monkeypatch.setattr(recurring_api.repo, "get_recurring", fake_get)
    monkeypatch.setattr(recurring_api.services, "update_recurring", fake_update)
    await _stub_load_row(monkeypatch)

    row = await recurring_api.update_recurring(
        1, RecurringUpdateRequest(amount="20.00"), _Session()
    )
    assert row.payee == "ACME"


async def test_update_recurring_forwards_label_id_only_when_present(
    monkeypatch,
) -> None:
    """A present ``label_id`` (null included) is an edit; an absent one is not."""
    captured: list[dict] = []

    async def fake_get(_s, item_id):
        return _item(item_id)

    async def fake_update(_s, item, edits):
        captured.append(edits)
        return item

    monkeypatch.setattr(recurring_api.repo, "get_recurring", fake_get)
    monkeypatch.setattr(recurring_api.services, "update_recurring", fake_update)
    await _stub_load_row(monkeypatch)

    for body in (
        RecurringUpdateRequest(amount="20.00"),
        RecurringUpdateRequest(label_id=7),
        RecurringUpdateRequest(label_id=None),
    ):
        await recurring_api.update_recurring(1, body, _Session())
    assert "label_id" not in captured[0]
    assert captured[1]["label_id"] == 7
    assert "label_id" in captured[2] and captured[2]["label_id"] is None


async def test_update_recurring_404(monkeypatch) -> None:
    async def fake_get(_s, item_id):
        return None

    monkeypatch.setattr(recurring_api.repo, "get_recurring", fake_get)
    with pytest.raises(HTTPException) as exc:
        await recurring_api.update_recurring(99, RecurringUpdateRequest(), _Session())
    assert exc.value.status_code == 404


async def test_delete_recurring_ok(monkeypatch) -> None:
    deleted = []

    async def fake_get(_s, item_id):
        return _item(item_id) if item_id == 1 else None

    async def fake_soft(_s, item):
        deleted.append(item.id)

    async def fake_delete_overrides(_s, item_id, due_dates=None):
        cleared.append((item_id, due_dates))

    cleared: list = []
    monkeypatch.setattr(recurring_api.repo, "get_recurring", fake_get)
    monkeypatch.setattr(recurring_api.repo, "soft_delete_recurring", fake_soft)
    monkeypatch.setattr(recurring_api.repo, "delete_overrides", fake_delete_overrides)
    session = _Session()

    out = await recurring_api.delete_recurring(1, session)
    assert isinstance(out, Response)
    assert deleted == [1]
    # Deleting a series removes every override it had (#0318).
    assert cleared == [(1, None)]
    assert session.commits == 1


async def test_delete_recurring_404(monkeypatch) -> None:
    async def fake_get(_s, item_id):
        return None

    monkeypatch.setattr(recurring_api.repo, "get_recurring", fake_get)
    with pytest.raises(HTTPException) as exc:
        await recurring_api.delete_recurring(99, _Session())
    assert exc.value.status_code == 404


async def test_skip_recurring_ok(monkeypatch) -> None:
    modes = []

    async def fake_get(_s, item_id):
        return _item(item_id) if item_id == 1 else None

    async def fake_skip(_s, item, mode, asof):
        modes.append(mode)
        return item

    monkeypatch.setattr(recurring_api.repo, "get_recurring", fake_get)
    monkeypatch.setattr(recurring_api.services, "skip_recurring", fake_skip)
    await _stub_load_row(monkeypatch)

    row = await recurring_api.skip_recurring(
        1, RecurringSkipRequest(mode="overdue"), _Session()
    )
    assert row.payee == "ACME"
    assert modes == ["overdue"]


async def test_skip_recurring_404(monkeypatch) -> None:
    async def fake_get(_s, item_id):
        return None

    monkeypatch.setattr(recurring_api.repo, "get_recurring", fake_get)
    with pytest.raises(HTTPException) as exc:
        await recurring_api.skip_recurring(
            99, RecurringSkipRequest(mode="earliest"), _Session()
        )
    assert exc.value.status_code == 404


# ---- enter (Phase 3) --------------------------------------------------------


async def test_enter_recurring_ok(monkeypatch) -> None:
    async def fake_get(_s, item_id):
        return _item(item_id) if item_id == 1 else None

    async def fake_enter(_s, item, **kw):
        return item

    monkeypatch.setattr(recurring_api.repo, "get_recurring", fake_get)
    monkeypatch.setattr(recurring_api.services, "enter_recurring", fake_enter)
    await _stub_load_row(monkeypatch)

    row = await recurring_api.enter_recurring(
        1,
        RecurringEnterRequest(
            account_id=1,
            date=date(2026, 2, 15),
            amount="12.50",
            payee_id=1,
        ),
        _Session(),
    )
    assert row.payee == "ACME"


async def test_enter_recurring_maps_values(monkeypatch) -> None:
    captured: dict = {}

    async def fake_get(_s, item_id):
        return _item(1)

    async def fake_enter(_s, item, **kw):
        captured.update(kw)
        return item

    monkeypatch.setattr(recurring_api.repo, "get_recurring", fake_get)
    monkeypatch.setattr(recurring_api.services, "enter_recurring", fake_enter)
    await _stub_load_row(monkeypatch)

    await recurring_api.enter_recurring(
        1,
        RecurringEnterRequest(
            account_id=2,
            date=date(2026, 3, 1),
            amount="40.00",
            payee_id=3,
            memo="override",
            check_num="118",
            label_id=7,
        ),
        _Session(),
    )
    assert captured["account_id"] == 2
    assert captured["entry_date"] == date(2026, 3, 1)
    assert captured["amount"] == "40.00"
    assert captured["payee_id"] == 3
    assert captured["memo"] == "override"
    assert captured["check_num"] == "118"
    assert captured["label_id"] == 7


async def test_enter_recurring_label_defaults_to_the_series_and_null_clears(
    monkeypatch,
) -> None:
    """An absent ``label_id`` means the series label; an explicit null clears."""
    captured: list = []

    async def fake_get(_s, item_id):
        return _item(1)

    async def fake_enter(_s, item, **kw):
        captured.append(kw["label_id"])
        return item

    monkeypatch.setattr(recurring_api.repo, "get_recurring", fake_get)
    monkeypatch.setattr(recurring_api.services, "enter_recurring", fake_enter)
    await _stub_load_row(monkeypatch)

    values = {
        "account_id": 1,
        "date": date(2026, 3, 1),
        "amount": "40.00",
        "payee_id": 1,
    }
    await recurring_api.enter_recurring(1, RecurringEnterRequest(**values), _Session())
    await recurring_api.enter_recurring(
        1, RecurringEnterRequest(**values, label_id=None), _Session()
    )
    assert captured == ["series", None]


async def test_enter_recurring_404(monkeypatch) -> None:
    async def fake_get(_s, item_id):
        return None

    monkeypatch.setattr(recurring_api.repo, "get_recurring", fake_get)
    with pytest.raises(HTTPException) as exc:
        await recurring_api.enter_recurring(
            99,
            RecurringEnterRequest(
                account_id=1, date=date(2026, 2, 15), amount="10.00", payee_id=1
            ),
            _Session(),
        )
    assert exc.value.status_code == 404


async def test_enter_recurring_value_error_400(monkeypatch) -> None:
    async def fake_get(_s, item_id):
        return _item(1)

    async def fake_enter(_s, item, **kw):
        raise ValueError("no pending occurrence to enter")

    monkeypatch.setattr(recurring_api.repo, "get_recurring", fake_get)
    monkeypatch.setattr(recurring_api.services, "enter_recurring", fake_enter)
    with pytest.raises(HTTPException) as exc:
        await recurring_api.enter_recurring(
            1,
            RecurringEnterRequest(
                account_id=1, date=date(2026, 2, 15), amount="10.00", payee_id=1
            ),
            _Session(),
        )
    assert exc.value.status_code == 400


async def test_enter_recurring_missing_payee_404(monkeypatch) -> None:
    async def fake_get(_s, item_id):
        return _item(1)

    async def fake_enter(_s, item, **kw):
        raise LookupError("payee 99 does not exist")

    monkeypatch.setattr(recurring_api.repo, "get_recurring", fake_get)
    monkeypatch.setattr(recurring_api.services, "enter_recurring", fake_enter)
    with pytest.raises(HTTPException) as exc:
        await recurring_api.enter_recurring(
            1,
            RecurringEnterRequest(
                account_id=1, date=date(2026, 2, 15), amount="10.00", payee_id=99
            ),
            _Session(),
        )
    assert exc.value.status_code == 404


# ---- compose_series (pure) --------------------------------------------------


def test_compose_series_folds_in_occurrence_and_overdue() -> None:
    row = compose_series(
        _item(1),
        "ACME",
        "Checking",
        _occurrence(),  # due 2026-02-15
        date(2026, 2, 20),  # 5 days later -> overdue
        last_posted=date(2026, 1, 20),
    )
    assert row.payee == "ACME"
    assert row.account_name == "Checking"
    assert row.frequency == "monthly"
    assert row.frequency_label == "Monthly"
    assert row.kind == "bill"
    assert row.due_date == date(2026, 2, 15)
    assert row.occurrence_status == "pending"
    assert row.scheduled_amount == "12.50"
    assert row.overdue_days == 5
    assert row.amount == "12.50"
    assert row.last_posted == date(2026, 1, 20)


def test_compose_series_last_posted_defaults_none() -> None:
    row = compose_series(_item(1), "ACME", "Checking", _occurrence(), date(2026, 2, 20))
    assert row.last_posted is None


def test_compose_series_without_occurrence_not_overdue() -> None:
    row = compose_series(_item(1), "ACME", None, None, date(2026, 2, 20))
    assert row.due_date is None
    assert row.occurrence_status is None
    assert row.scheduled_amount is None
    assert row.overdue_days == 0


def test_compose_series_once_has_no_period_label() -> None:
    item = _item(1)
    item.frequency = "once"
    row = compose_series(item, "Acme", "Checking", _occurrence(), date(2026, 2, 20))
    assert row.frequency_label == "Only once"


def test_compose_series_folds_in_its_label() -> None:
    label = Label(id=1, name="utilities", color="#2563eb", spending_visible=True)
    row = compose_series(
        _item(1), "ACME", "Checking", _occurrence(), date(2026, 2, 20), label
    )
    assert row.label is not None
    assert (row.label.id, row.label.name, row.label.color) == (
        1,
        "utilities",
        "#2563eb",
    )
    # No label -> None.
    row0 = compose_series(
        _item(1), "ACME", "Checking", _occurrence(), date(2026, 2, 20)
    )
    assert row0.label is None


# ---- frequencies endpoint ---------------------------------------------------


async def test_list_frequencies_returns_twelve_with_steps() -> None:
    opts = await recurring_api.list_frequencies()
    assert len(opts) == 12
    keys = [o.key for o in opts]
    assert "every4months" in keys
    assert "every6months" in keys
    by_key = {o.key: o for o in opts}
    # Month-based steps are calendar months; day/week are day counts.
    assert by_key["monthly"].months == 1
    assert by_key["monthly"].days == 0
    assert by_key["every4months"].months == 4
    assert by_key["every6months"].months == 6
    assert by_key["daily"].days == 1
    assert by_key["once"].months == 0
    assert by_key["once"].days == 0


async def test_create_recurring_passes_label_id(monkeypatch) -> None:
    captured: dict = {}

    async def fake_create(_s, **kw):
        captured.update(kw)
        return _item(9)

    monkeypatch.setattr(recurring_api.services, "create_recurring", fake_create)
    await _stub_load_row(monkeypatch)

    body = RecurringCreateRequest(
        kind=RecurringKind.BILL,
        payee_id=1,
        account_id=1,
        amount="12.50",
        frequency="monthly",
        next_date=date(2026, 2, 15),
        label_id=7,
    )
    await recurring_api.create_recurring(body, _Session())
    assert captured["label_id"] == 7

    # Omitting label_id still works (defaults to no label).
    body2 = RecurringCreateRequest(
        kind=RecurringKind.BILL,
        payee_id=1,
        account_id=1,
        amount="12.50",
        frequency="monthly",
        next_date=date(2026, 2, 15),
    )
    await recurring_api.create_recurring(body2, _Session())
    assert captured["label_id"] is None


def test_compose_series_reports_the_current_occurrences_override() -> None:
    """#0321: the grid row's scheduled amount is the effective amount, and the
    row says when that differs from the series amount."""
    pending = RecurringOccurrence(
        id=1,
        item_id=1,
        seq=0,
        due_date=date(2026, 2, 15),
        scheduled_amount=None,
        status=OccurrenceStatus.PENDING,
    )
    plain = compose_series(_item(1), "ACME", "Checking", pending, date(2026, 2, 1))
    assert (plain.scheduled_amount, plain.amount_overridden) == (plain.amount, False)

    overridden = compose_series(
        _item(1),
        "ACME",
        "Checking",
        pending,
        date(2026, 2, 1),
        overrides={
            date(2026, 2, 15): Decimal("180.00"),
            date(2026, 3, 15): Decimal("1"),
        },
    )
    assert overridden.scheduled_amount == "180.00"
    assert overridden.amount_overridden is True

    later_only = compose_series(
        _item(1),
        "ACME",
        "Checking",
        pending,
        date(2026, 2, 1),
        overrides={date(2026, 3, 15): Decimal("1")},
    )
    assert later_only.amount_overridden is False
