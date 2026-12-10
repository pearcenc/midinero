"""Paired recurring transfers, using synthetic data on disposable SQLite (#0387)."""

from datetime import date
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select
from test_budget_integration import clean  # noqa: F401

from app import clock, services
from app import repositories as repo
from app.budget_service import build_budget
from app.db import SessionFactory
from app.forecast_service import build_forecast
from app.main import app
from app.models import LedgerEntry, RecurringItem, Transfer

pytestmark = pytest.mark.integration
TODAY = date(2026, 3, 15)


async def make_transfer(session, **edits):
    source = await repo.create_account(
        session,
        name="Synthetic checking",
        kind="checking",
        institution_name=None,
        opening_balance=Decimal("1000"),
    )
    destination = await repo.create_account(
        session,
        name="Synthetic savings",
        kind="savings",
        institution_name=None,
        opening_balance=Decimal("500"),
    )
    payee = await repo.create_payee(session, "Synthetic savings transfer")
    values = {
        "kind": "bill",
        "payee_id": payee.id,
        "account_id": source.id,
        "to_account_id": destination.id,
        "amount": "100.00",
        "frequency": "monthly",
        "next_date": date(2026, 1, 31),
        "remaining_count": 4,
        "memo": None,
    }
    item = await services.create_recurring(session, **(values | edits))
    return item, source, destination, payee


async def test_paired_projection_selection_override_budget_and_entry(monkeypatch):
    monkeypatch.setattr(clock, "today", lambda: TODAY)
    async with SessionFactory() as session:
        item, source, destination, payee = await make_transfer(session)
        await services.set_occurrence_amounts(
            session, item, [(date(2026, 2, 28), "125.25")]
        )
        both = await build_forecast(session, TODAY, date(2026, 4, 30))
        assert len(both.transactions) == 8
        for due in (
            date(2026, 1, 31),
            date(2026, 2, 28),
            date(2026, 3, 31),
            date(2026, 4, 30),
        ):
            legs = [t for t in both.transactions if t.due_date == due]
            assert len(legs) == 2
            assert {t.item_id for t in legs} == {item.id}
            assert sum(Decimal(t.amount) for t in legs) == 0
            assert {t.projection_date for t in legs} == {max(TODAY, due)}
        for ids, expected in (([source.id], "774.75"), ([destination.id], "725.25")):
            one = await build_forecast(session, TODAY, date(2026, 4, 30), ids)
            assert {t.account_id for t in one.transactions} == set(ids)
            assert len(one.accounts) == 1
            assert Decimal(one.accounts[0].daily[0].balance) == Decimal(expected)
        for points in zip(*(a.daily for a in both.accounts), strict=True):
            assert sum(Decimal(p.balance) for p in points) == Decimal("1500")
        budget = await build_budget(session, TODAY, date(2026, 4, 30))
        assert all(Decimal(row.reference_amount) == 0 for row in budget.rows)
        assert await repo.list_match_candidates(session, source.id) == []
        await services.skip_recurring(session, item, "earliest", TODAY)
        assert item.remaining_count == 3
        await services.enter_recurring(
            session,
            item,
            account_id=source.id,
            entry_date=TODAY,
            amount="125.25",
            payee_id=payee.id,
            memo=None,
            check_num=None,
        )
        assert item.remaining_count == 2
        link = (await session.execute(select(Transfer))).scalar_one()
        entries = await repo.get_ledger_entries(
            session, [link.from_entry_id, link.to_entry_id]
        )
        assert entries[link.from_entry_id].amount == Decimal("-125.25")
        assert entries[link.to_entry_id].amount == Decimal("125.25")
        assert entries[link.to_entry_id].account_id == destination.id
        after = await build_forecast(session, TODAY, date(2026, 4, 30))
        assert len(after.transactions) == 4
        assert all(t.due_date >= date(2026, 3, 31) for t in after.transactions)
        assert sum(Decimal(a.current_balance) for a in after.accounts) == Decimal(
            "1500"
        )


async def test_api_converts_legacy_bill_only_when_destination_is_chosen(monkeypatch):
    monkeypatch.setattr(clock, "today", lambda: TODAY)
    async with SessionFactory() as session:
        item, source, destination, payee = await make_transfer(
            session, to_account_id=None
        )
        before = await build_forecast(session, TODAY, date(2026, 4, 30))
        assert len(before.transactions) == 4
        item_id = item.id
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.patch(
            f"/api/recurring/{item_id}", json={"to_account_id": destination.id}
        )
        assert response.status_code == 200, response.text
        assert response.json()["to_account_id"] == destination.id
        projection = await client.get(
            "/api/forecast", params={"start": TODAY.isoformat(), "end": "2026-04-30"}
        )
        assert len(projection.json()["transactions"]) == 8
        for edit in (
            {"account_id": destination.id},
            {"kind": "deposit"},
            {"budget_only": True},
            {"to_account_id": 999999},
        ):
            response = await client.patch(f"/api/recurring/{item_id}", json=edit)
            assert response.status_code in (400, 404), response.text
        response = await client.patch(
            f"/api/recurring/{item_id}",
            json={"to_account_id": None, "payee_id": payee.id},
        )
        assert response.status_code == 200, response.text
    async with SessionFactory() as session:
        assert (await session.get(RecurringItem, item_id)).to_account_id is None
        assert (await session.execute(select(LedgerEntry))).scalars().all() == []
        assert await repo.account_balance(session, source.id) == Decimal("1000")


async def test_reporting_forecast_includes_receiving_leg(monkeypatch):
    from test_integration import _agent_forecast

    monkeypatch.setattr(clock, "today", lambda: TODAY)
    async with SessionFactory() as session:
        item, source, destination, _ = await make_transfer(session)
        expected = await build_forecast(session, TODAY, date(2026, 4, 30))
    rows = await _agent_forecast(TODAY, date(2026, 4, 30), destination.id)
    incoming = [r for r in rows if r["record_type"] == "transaction"]
    assert len(incoming) == 4
    assert all(r["item_id"] == item.id and r["amount_cents"] == 10000 for r in incoming)
    assert [r["projection_date"] for r in incoming] == [
        t.projection_date.isoformat()
        for t in expected.transactions
        if t.account_id == destination.id
    ]
    outgoing = await _agent_forecast(TODAY, date(2026, 4, 30), source.id)
    assert (
        sum(r["amount_cents"] for r in outgoing if r["record_type"] == "transaction")
        == -40000
    )


async def test_future_entry_is_projected_once_as_linked_ledger_legs(monkeypatch):
    monkeypatch.setattr(clock, "today", lambda: TODAY)
    async with SessionFactory() as session:
        item, source, destination, payee = await make_transfer(
            session, frequency="once", remaining_count=1, next_date=date(2026, 3, 31)
        )
        await services.enter_recurring(
            session,
            item,
            account_id=source.id,
            entry_date=date(2026, 3, 31),
            amount="100",
            payee_id=payee.id,
            memo=None,
            check_num=None,
        )
        result = await build_forecast(session, TODAY, date(2026, 4, 30))
        assert len(result.transactions) == 2
        assert all(
            t.item_id < 0 and t.due_date == date(2026, 3, 31)
            for t in result.transactions
        )
        assert {t.account_id for t in result.transactions} == {
            source.id,
            destination.id,
        }
        assert [Decimal(a.current_balance) for a in result.accounts] == [
            Decimal("1000"),
            Decimal("500"),
        ]
        assert sum(Decimal(a.daily[-1].balance) for a in result.accounts) == Decimal(
            "1500"
        )
        budget = await build_budget(session, TODAY, date(2026, 4, 30))
        assert all(Decimal(row.actual) == 0 for row in budget.rows)


async def test_overdue_skip_and_deactivation_remove_both_legs(monkeypatch):
    monkeypatch.setattr(clock, "today", lambda: TODAY)
    async with SessionFactory() as session:
        item, _, _, _ = await make_transfer(session)
        await services.skip_recurring(session, item, "overdue", TODAY)
        result = await build_forecast(session, TODAY, date(2026, 4, 30))
        assert item.remaining_count == 2
        assert len(result.transactions) == 4
        assert all(t.due_date >= TODAY for t in result.transactions)
        await services.update_recurring(session, item, {"active": False})
        assert (
            await build_forecast(session, TODAY, date(2026, 4, 30))
        ).transactions == []


async def test_destination_validation_and_reconciliation_require_a_complete_pair(
    monkeypatch,
):
    from app.models import EntryKind, EntrySource
    from app.services import LedgerEdit

    monkeypatch.setattr(clock, "today", lambda: TODAY)
    async with SessionFactory() as session:
        item, source, destination, _ = await make_transfer(session)
        credit = await repo.create_account(
            session, name="Synthetic card", kind="credit", institution_name=None
        )
        await session.commit()
        with pytest.raises(ValueError, match="bank account"):
            await services.update_recurring(session, item, {"to_account_id": credit.id})
        entry = await repo.create_ledger_entry(
            session,
            account_id=source.id,
            entry_date=TODAY,
            amount=Decimal("-100"),
            payee="Synthetic",
            memo=None,
            check_num=None,
        )
        entry.source = EntrySource.IMPORTED
        await session.commit()
        with pytest.raises(ValueError, match="linked transfer"):
            await services.match_entry_to_series(session, entry, item.id)
        paired = await services.create_ledger_entry(
            session,
            source.id,
            LedgerEdit(TODAY, Decimal("100"), "Synthetic", None, None),
            kind=EntryKind.TRANSFER,
            to_account_id=destination.id,
        )
        paired.source = EntrySource.IMPORTED
        await session.commit()
        await services.match_entry_to_series(session, paired, item.id)
        await services.accept_occurrence_link(session, paired)
        assert item.remaining_count == 3
        assert (
            len((await build_forecast(session, TODAY, date(2026, 4, 30))).transactions)
            == 6
        )


async def test_failed_entry_rolls_back_both_transfer_legs(monkeypatch):
    monkeypatch.setattr(clock, "today", lambda: TODAY)
    async with SessionFactory() as session:
        item, source, _, payee = await make_transfer(session)
        item_id = item.id

        async def fail_link(*args, **kwargs):
            raise RuntimeError("synthetic failure after both legs")

        monkeypatch.setattr(repo, "create_occurrence_link", fail_link)
        with pytest.raises(RuntimeError, match="synthetic failure"):
            await services.enter_recurring(
                session,
                item,
                account_id=source.id,
                entry_date=TODAY,
                amount="100",
                payee_id=payee.id,
                memo=None,
                check_num=None,
            )
        await session.rollback()
    async with SessionFactory() as session:
        assert (await session.execute(select(Transfer))).scalars().all() == []
        assert (await session.execute(select(LedgerEntry))).scalars().all() == []
        assert (await session.get(RecurringItem, item_id)).remaining_count == 4
        assert (await repo.get_pending_occurrence(session, item_id)).due_date == date(
            2026, 1, 31
        )


async def test_relationship_updates_flush_only_the_valid_result(monkeypatch):
    monkeypatch.setattr(clock, "today", lambda: TODAY)
    async with SessionFactory() as session:
        item, source, destination, payee = await make_transfer(session)
        await services.update_recurring(
            session, item, {"account_id": destination.id, "to_account_id": source.id}
        )
        assert (item.account_id, item.to_account_id) == (destination.id, source.id)
        await services.update_recurring(
            session,
            item,
            {"to_account_id": None, "budget_only": True, "payee_id": payee.id},
        )
        assert item.budget_only and item.to_account_id is None
        await services.update_recurring(
            session, item, {"to_account_id": source.id, "budget_only": False}
        )
        assert not item.budget_only and item.to_account_id == source.id
        await services.update_recurring(
            session,
            item,
            {"to_account_id": None, "kind": "deposit", "payee_id": payee.id},
        )
        assert item.kind.value == "deposit" and item.to_account_id is None


async def test_transfer_creation_and_entry_need_no_payee_and_create_none(monkeypatch):
    from app.models import Payee

    monkeypatch.setattr(clock, "today", lambda: TODAY)
    async with SessionFactory() as session:
        source = await repo.create_account(
            session, name="Source", kind="checking", institution_name=None
        )
        destination = await repo.create_account(
            session, name="Destination", kind="savings", institution_name=None
        )
        await session.commit()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/recurring",
            json={
                "kind": "bill",
                "account_id": source.id,
                "to_account_id": destination.id,
                "amount": "234",
                "frequency": "once",
                "next_date": TODAY.isoformat(),
            },
        )
        assert response.status_code == 201, response.text
        item = response.json()
        assert item["payee_id"] is None
        entered = await client.post(
            f"/api/recurring/{item['id']}/enter",
            json={
                "account_id": source.id,
                "amount": "234",
                "date": TODAY.isoformat(),
            },
        )
        assert entered.status_code == 200, entered.text
    async with SessionFactory() as session:
        assert (await session.execute(select(Payee))).scalars().all() == []
        assert len((await session.execute(select(Transfer))).scalars().all()) == 1
