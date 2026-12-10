"""Allowance catch-up and read parity on one disposable file (#0380)."""

from datetime import date
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from test_budget_integration import clean  # noqa: F401

from app import clock, services
from app import repositories as repo
from app.budget_service import build_budget
from app.db import SessionFactory
from app.forecast_service import build_forecast
from app.main import app
from app.models import OccurrenceStatus

pytestmark = pytest.mark.integration


async def make_series(session, **edits):
    account = await repo.create_account(
        session,
        name="Synthetic allowance checking",
        kind="checking",
        institution_name=None,
    )
    payee = await repo.create_payee(session, "Synthetic household allowance")
    label = await repo.create_label(session, "Household")
    await session.commit()
    values = {
        "kind": "bill",
        "payee_id": payee.id,
        "account_id": account.id,
        "amount": "100.00",
        "frequency": "monthly",
        "next_date": date(2026, 1, 31),
        "remaining_count": 4,
        "memo": None,
        "label_id": label.id,
        "budget_only": True,
    }
    item = await services.create_recurring(session, **(values | edits))
    return item, account, payee


async def test_virtual_reads_and_persisted_catchup_share_counts_overrides_and_anchors(
    monkeypatch,
):
    monkeypatch.setattr(clock, "today", lambda: date(2026, 1, 31))
    async with SessionFactory() as session:
        item, account, _ = await make_series(session)
        await services.set_occurrence_amounts(
            session, item, [(date(2026, 2, 28), "250.00")]
        )
        monkeypatch.setattr(clock, "today", lambda: date(2026, 4, 1))
        before = await build_budget(session, date(2026, 4, 1), date(2026, 4, 30))
        projected = await build_forecast(session, date(2026, 1, 1), date(2026, 5, 31))
        assert [(row.due_date, row.amount) for row in projected.transactions] == [
            (date(2026, 4, 30), "-100.00")
        ]
        pending = await repo.get_pending_occurrence(session, item.id)
        assert pending.due_date == date(2026, 1, 31)  # Reads did not write.
        grid = services.compose_series(
            item, "Synthetic allowance", account.name, pending, clock.today()
        )
        assert (grid.due_date, grid.remaining_count, grid.overdue_days) == (
            date(2026, 4, 30),
            1,
            0,
        )
        assert await services.dismiss_elapsed(session, clock.today()) == 3
        await session.commit()
        assert item.remaining_count == 1
        occurrences = await repo.list_occurrences(session, item.id)
        assert [
            (row.due_date, row.status, row.scheduled_amount) for row in occurrences
        ] == [
            (date(2026, 1, 31), OccurrenceStatus.DISMISSED, Decimal("100.00")),
            (date(2026, 2, 28), OccurrenceStatus.DISMISSED, Decimal("250.00")),
            (date(2026, 3, 31), OccurrenceStatus.DISMISSED, Decimal("100.00")),
            (date(2026, 4, 30), OccurrenceStatus.PENDING, None),
        ]
        assert await services.dismiss_elapsed(session, clock.today()) == 0
        after = await build_budget(session, date(2026, 4, 1), date(2026, 4, 30))
        assert after == before
        assert await repo.account_balance(session, account.id) == Decimal("0.00")
        assert (
            await session.execute(text("SELECT count(*) FROM ledger_entries"))
        ).scalar_one() == 0
        assert (
            await session.execute(text("SELECT count(*) FROM ledger_occurrence_links"))
        ).scalar_one() == 0


async def test_existing_later_pending_row_is_reused_and_final_count_exhausts(
    monkeypatch,
):
    monkeypatch.setattr(clock, "today", lambda: date(2026, 1, 31))
    async with SessionFactory() as session:
        item, _, _ = await make_series(session, remaining_count=2)
        later = await repo.create_occurrence(
            session, item_id=item.id, seq=1, due_date=date(2026, 2, 28)
        )
        await session.commit()
        assert await services.dismiss_elapsed(session, date(2026, 2, 1)) == 1
        assert (await repo.get_pending_occurrence(session, item.id)).id == later.id
        assert item.next_date == date(2026, 2, 28)
        assert await services.dismiss_elapsed(session, date(2026, 3, 1)) == 1
        assert item.remaining_count == 0
        assert await repo.get_pending_occurrence(session, item.id) is None
        assert await services.dismiss_elapsed(session, date(2026, 3, 1)) == 0


async def test_flag_transition_dismisses_old_dates_and_enter_is_refused(monkeypatch):
    monkeypatch.setattr(clock, "today", lambda: date(2026, 3, 1))
    async with SessionFactory() as session:
        item, account, payee = await make_series(session, budget_only=False)
        await services.update_recurring(session, item, {"budget_only": True})
        assert item.remaining_count == 2
        assert item.next_date == date(2026, 3, 31)
        with pytest.raises(ValueError, match="cannot be entered"):
            await services.enter_recurring(
                session,
                item,
                account_id=account.id,
                entry_date=clock.today(),
                amount="100.00",
                payee_id=payee.id,
                memo=None,
                check_num=None,
            )
        monkeypatch.setattr(clock, "today", lambda: date(2026, 4, 1))
        await services.update_recurring(session, item, {"budget_only": False})
        assert item.remaining_count == 1
        assert item.next_date == date(2026, 4, 30)
        monkeypatch.setattr(clock, "today", lambda: date(2026, 5, 1))
        assert await services.dismiss_elapsed(session, clock.today()) == 0
        assert (await repo.get_pending_occurrence(session, item.id)).due_date == date(
            2026, 4, 30
        )


async def test_deposit_is_rejected_at_service_api_and_storage(monkeypatch):
    monkeypatch.setattr(clock, "today", lambda: date(2026, 1, 31))
    async with SessionFactory() as session:
        item, _, _ = await make_series(session)
        with pytest.raises(ValueError, match="only a bill"):
            await services.update_recurring(session, item, {"kind": "deposit"})
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.patch(
                f"/api/recurring/{item.id}", json={"kind": "deposit"}
            )
        assert response.status_code == 400
        with pytest.raises(IntegrityError):
            await session.execute(
                text("UPDATE recurring_items SET kind='deposit' WHERE id=:id"),
                {"id": item.id},
            )
        await session.rollback()


async def test_one_time_today_and_inactive_series(monkeypatch):
    monkeypatch.setattr(clock, "today", lambda: date(2026, 1, 31))
    async with SessionFactory() as session:
        item, _, _ = await make_series(session, frequency="once", remaining_count=None)
        assert await services.dismiss_elapsed(session, clock.today()) == 0
        item.active = False
        await session.commit()
        assert await services.dismiss_elapsed(session, date(2026, 2, 1)) == 0
        item.active = True
        assert await services.dismiss_elapsed(session, date(2026, 2, 1)) == 1
        await session.commit()
        assert await repo.get_pending_occurrence(session, item.id) is None


async def test_curated_reads_normalize_the_same_pointer_without_writing(monkeypatch):
    from app.db import engine

    monkeypatch.setattr(clock, "today", lambda: date(2026, 1, 31))
    async with SessionFactory() as session:
        item, _, _ = await make_series(session)
        await services.set_occurrence_amounts(
            session, item, [(date(2026, 4, 30), "175.00")]
        )
        item_id = item.id
    await engine.dispose()
    monkeypatch.setattr(clock, "today", lambda: date(2026, 4, 1))
    async with SessionFactory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT due_date,remaining_count,overdue_days,scheduled_amount_cents,budget_only "
                    "FROM agent_reporting_recurring_items WHERE recurring_item_id=:id"
                ),
                {"id": item_id},
            )
        ).one()
        assert tuple(row) == ("2026-04-30", 1, 0, 17500, 1)
        assert (
            await session.execute(
                text(
                    "SELECT occurrence_status FROM agent_reporting_recurring_occurrences WHERE recurring_item_id=:id"
                ),
                {"id": item_id},
            )
        ).scalar_one() == "dismissed"
        assert (await repo.get_pending_occurrence(session, item_id)).due_date == date(
            2026, 1, 31
        )
        item = await repo.get_recurring(session, item_id)
        assert await services.upcoming_occurrence_dates(session, item) == [
            date(2026, 4, 30)
        ]
        await services.dismiss_elapsed(session, clock.today())
        await session.commit()
        persisted = (
            await session.execute(
                text(
                    "SELECT due_date,remaining_count,overdue_days,scheduled_amount_cents,budget_only "
                    "FROM agent_reporting_recurring_items WHERE recurring_item_id=:id"
                ),
                {"id": item_id},
            )
        ).one()
        assert persisted == row


async def test_matching_excludes_allowance_and_rejects_preexisting_proposal(
    monkeypatch,
):
    from app.models import EntrySource

    monkeypatch.setattr(clock, "today", lambda: date(2026, 1, 31))
    async with SessionFactory() as session:
        item, account, payee = await make_series(session)
        pending = await repo.get_pending_occurrence(session, item.id)
        entry = await repo.create_ledger_entry(
            session,
            account_id=account.id,
            entry_date=clock.today(),
            amount=Decimal("-100.00"),
            payee=payee.name,
            memo=None,
            check_num=None,
        )
        entry.source = EntrySource.IMPORTED
        await session.commit()
        assert await repo.list_match_candidates(session, account.id) == []
        with pytest.raises(ValueError, match="cannot be entered or reconciled"):
            await services.match_entry_to_series(session, entry, item.id)
        await repo.create_occurrence_link(
            session,
            ledger_entry_id=entry.id,
            occurrence_id=pending.id,
            source="manual",
            status="proposed",
        )
        await session.commit()
        with pytest.raises(ValueError, match="cannot be entered or reconciled"):
            await services.accept_occurrence_link(session, entry)
        assert (await repo.get_pending_occurrence(session, item.id)).id == pending.id
        assert await repo.account_balance(session, account.id) == Decimal("-100.00")


async def test_startup_catchup_uses_current_local_day_after_restart(monkeypatch):
    from app.main import _catch_up_budget_only

    monkeypatch.setattr(clock, "today", lambda: date(2026, 1, 31))
    async with SessionFactory() as session:
        item, account, _ = await make_series(session)
        item_id, account_id = item.id, account.id
    monkeypatch.setattr(clock, "today", lambda: date(2026, 3, 31))
    await _catch_up_budget_only()
    await _catch_up_budget_only()
    async with SessionFactory() as session:
        item = await repo.get_recurring(session, item_id)
        assert item.remaining_count == 2
        assert (await repo.get_pending_occurrence(session, item_id)).due_date == date(
            2026, 3, 31
        )
        assert await repo.account_balance(session, account_id) == Decimal("0.00")
