"""Integration tests for per-occurrence amount overrides (feature #0317).

Story #0318: the override store, the effective-amount rule on advance, and the
series-edit rules, against the disposable test database. Ported from midinero's
equivalent module (midinero #0251, commit ``ea3b0a5``).
"""

from __future__ import annotations

import json
import os
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
from conftest import delete_tables
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app import clock, services
from app import repositories as repo
from app.config import Settings
from app.db import SessionFactory
from app.forecast_service import build_forecast
from app.importmoney import MoneySeriesRow
from app.main import app
from app.models import (
    EntrySource,
    LedgerEntry,
    LinkSource,
    LinkStatus,
    OccurrenceStatus,
    RecurringItem,
    RecurringOccurrence,
    RecurringOccurrenceOverride,
)
from app.recurring import occurrence_dates
from app.sql_query import FinancialQueryError, execute_financial_query

_HAS_DB = bool(os.environ.get("MIDINERO_DATABASE_URL"))

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _HAS_DB, reason="MIDINERO_DATABASE_URL not set"),
]


_TABLES = (
    "money_import_record",
    "ledger_occurrence_links",
    "recurring_occurrence_overrides",
    "recurring_occurrences",
    "recurring_items",
    "ledger_entries",
    "payees",
    "labels",
    "accounts",
)


async def _delete_rows() -> None:
    async with SessionFactory() as session:
        await delete_tables(session, _TABLES)
        await session.commit()


@pytest.fixture(autouse=True)
async def _clean_db() -> None:
    # Cleans after as well as before: later modules' own fixtures do not all
    # know the recurring tables this one fills.
    if not _HAS_DB:
        yield
        return
    from app.db import engine

    await _delete_rows()
    await engine.dispose()
    yield
    await _delete_rows()
    await engine.dispose()


@pytest.fixture
async def client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


# A monthly $120 bill on a stable mid-month anchor. Deriving this as ``today +
# 7 days`` can land on the 29th–31st, where moving to the next occurrence
# intentionally changes the monthly anchor and invalidates tests about otherwise
# unchanged schedules (#0372).
_TODAY = clock.today()
FIRST = date(
    _TODAY.year + (_TODAY.month == 12),
    (_TODAY.month % 12) + 1,
    15,
)


def _month(n: int) -> date:
    """The n-th monthly occurrence after FIRST, on the forecast's own chain."""
    return occurrence_dates(FIRST, "monthly", limit=n + 1)[-1]


async def _bill(
    session,
    *,
    amount: str = "120.00",
    frequency: str = "monthly",
    remaining_count: int | None = None,
) -> RecurringItem:
    account = await repo.create_account(
        session,
        name=f"Override checking {frequency}",
        kind="checking",
        institution_name=None,
        opening_balance=Decimal("1000.00"),
    )
    payee = await repo.create_payee(session, f"Override payee {frequency}")
    return await services.create_recurring(
        session,
        kind="bill",
        payee_id=payee.id,
        account_id=account.id,
        amount=amount,
        frequency=frequency,
        next_date=FIRST,
        remaining_count=remaining_count,
        memo=None,
    )


async def _override_map(session, item_id: int) -> dict[date, Decimal]:
    return (await repo.override_amounts(session, [item_id])).get(item_id, {})


async def _projected(session, item: RecurringItem) -> dict[date, Decimal]:
    result = await build_forecast(
        session, FIRST, FIRST + timedelta(days=200), [item.account_id]
    )
    return {
        t.due_date: Decimal(t.amount)
        for t in result.transactions
        if t.item_id == item.id
    }


async def test_forecast_projects_each_override_on_its_date_only() -> None:
    async with SessionFactory() as session:
        item = await _bill(session)
        await repo.set_override(session, item.id, _month(2), Decimal("180.00"))
        await repo.set_override(session, item.id, _month(4), Decimal("95.50"))
        await session.commit()
        projected = await _projected(session, item)

    assert projected[_month(2)] == Decimal("-180.00")
    assert projected[_month(4)] == Decimal("-95.50")
    others = {d: a for d, a in projected.items() if d not in {_month(2), _month(4)}}
    assert others and set(others.values()) == {Decimal("-120.00")}


async def test_pending_occurrence_carries_no_copied_amount() -> None:
    async with SessionFactory() as session:
        item = await _bill(session)
        pending = await repo.get_pending_occurrence(session, item.id)
        assert pending is not None
        assert pending.scheduled_amount is None
        # The database refuses a pending row that records an amount.
        pending.scheduled_amount = Decimal("120.00")
        with pytest.raises(IntegrityError):
            await session.commit()


async def test_series_amount_payee_account_label_memo_edits_keep_overrides() -> None:
    async with SessionFactory() as session:
        item = await _bill(session)
        await repo.set_override(session, item.id, FIRST, Decimal("150.00"))
        await repo.set_override(session, item.id, _month(3), Decimal("80.00"))
        other_account = await repo.create_account(
            session,
            name="Override savings",
            kind="savings",
            institution_name=None,
            opening_balance=Decimal("0"),
        )
        other_payee = await repo.create_payee(session, "Override renamed payee")
        label = await services.ensure_label(session, "override-label")
        await session.commit()

        await services.update_recurring(
            session,
            item,
            {
                "amount": "130.00",
                "payee_id": other_payee.id,
                "account_id": other_account.id,
                "label_id": label.id,
                "memo": "renewal",
            },
        )
        assert await _override_map(session, item.id) == {
            FIRST: Decimal("150.00"),
            _month(3): Decimal("80.00"),
        }
        projected = await _projected(session, item)

    assert projected[FIRST] == Decimal("-150.00")
    assert projected[_month(1)] == Decimal("-130.00")
    assert projected[_month(3)] == Decimal("-80.00")


async def test_next_date_change_discards_only_stranded_overrides() -> None:
    async with SessionFactory() as session:
        item = await _bill(session)
        for n, amount in ((0, "150.00"), (2, "80.00"), (3, "70.00")):
            await repo.set_override(session, item.id, _month(n), Decimal(amount))
        await session.commit()

        # Moving the next date to the following occurrence keeps the later
        # overrides on the same calendar dates and strands the first one.
        await services.update_recurring(session, item, {"next_date": _month(1)})
        assert await _override_map(session, item.id) == {
            _month(2): Decimal("80.00"),
            _month(3): Decimal("70.00"),
        }

        # A shift off the cadence strands every remaining override.
        await services.update_recurring(
            session, item, {"next_date": _month(1) + timedelta(days=3)}
        )
        assert await _override_map(session, item.id) == {}
        pending = await repo.get_pending_occurrence(session, item.id)
        assert pending is not None
        assert pending.due_date == _month(1) + timedelta(days=3)


async def test_frequency_change_discards_stranded_overrides() -> None:
    async with SessionFactory() as session:
        item = await _bill(session)
        await repo.set_override(session, item.id, FIRST, Decimal("150.00"))
        await repo.set_override(session, item.id, _month(1), Decimal("80.00"))
        await session.commit()

        await services.update_recurring(session, item, {"frequency": "weekly"})
        # The pending date is still on the weekly schedule; a month later is not
        # (unless it happens to be a multiple of seven days away).
        kept = await _override_map(session, item.id)
        assert kept[FIRST] == Decimal("150.00")
        weekly = (_month(1) - FIRST).days % 7 == 0
        assert (_month(1) in kept) is weekly


async def test_remaining_count_change_discards_overrides_past_the_end() -> None:
    async with SessionFactory() as session:
        item = await _bill(session, remaining_count=6)
        await repo.set_override(session, item.id, _month(1), Decimal("80.00"))
        await repo.set_override(session, item.id, _month(4), Decimal("70.00"))
        await session.commit()

        await services.update_recurring(session, item, {"remaining_count": 3})
        assert await _override_map(session, item.id) == {_month(1): Decimal("80.00")}


async def test_deleting_a_series_removes_its_overrides(client) -> None:
    async with SessionFactory() as session:
        item = await _bill(session)
        await repo.set_override(session, item.id, _month(1), Decimal("80.00"))
        await session.commit()
        item_id = item.id

    resp = await client.delete(f"/api/recurring/{item_id}")
    assert resp.status_code == 204
    async with SessionFactory() as session:
        assert await _override_map(session, item_id) == {}


async def test_deactivating_through_an_edit_removes_overrides() -> None:
    async with SessionFactory() as session:
        item = await _bill(session)
        await repo.set_override(session, item.id, _month(1), Decimal("80.00"))
        await session.commit()
        await services.update_recurring(session, item, {"active": False})
        assert await _override_map(session, item.id) == {}


async def test_enter_records_the_override_and_the_next_pending_carries_its_own() -> (
    None
):
    async with SessionFactory() as session:
        item = await _bill(session)
        await repo.set_override(session, item.id, FIRST, Decimal("150.00"))
        await repo.set_override(session, item.id, _month(1), Decimal("175.00"))
        await session.commit()
        entered = await repo.get_pending_occurrence(session, item.id)
        assert entered is not None

        await services.enter_recurring(
            session,
            item,
            account_id=item.account_id,
            entry_date=FIRST,
            amount="149.00",
            payee_id=item.payee_id,
            memo=None,
            check_num=None,
        )
        await session.refresh(entered)
        assert entered.status == OccurrenceStatus.ENTERED
        assert entered.scheduled_amount == Decimal("150.00")
        # The entered occurrence's override moved into its record; the next
        # one is pending at its own override.
        assert await _override_map(session, item.id) == {_month(1): Decimal("175.00")}
        row = await _grid_row(session, item)
        assert row.due_date == _month(1)
        assert row.scheduled_amount == "175.00"


async def test_skip_records_the_series_amount_and_advances_onto_an_override() -> None:
    async with SessionFactory() as session:
        item = await _bill(session)
        await repo.set_override(session, item.id, _month(1), Decimal("175.00"))
        await session.commit()
        skipped = await repo.get_pending_occurrence(session, item.id)
        assert skipped is not None

        await services.skip_recurring(session, item, "earliest", clock.today())
        await session.refresh(skipped)
        assert skipped.status == OccurrenceStatus.SKIPPED
        assert skipped.scheduled_amount == Decimal("120.00")
        row = await _grid_row(session, item)
        assert row.due_date == _month(1)
        assert row.scheduled_amount == "175.00"
        projected = await _projected(session, item)
        assert FIRST not in projected
        assert projected[_month(1)] == Decimal("-175.00")


async def test_reconciliation_accept_records_the_override_and_matches_on_it() -> None:
    async with SessionFactory() as session:
        item = await _bill(session)
        await repo.set_override(session, item.id, FIRST, Decimal("180.00"))
        await session.commit()

        # The matcher scores the effective amount, not the series amount.
        candidates = await repo.list_match_candidates(session, item.account_id)
        assert [c.scheduled_amount for c in candidates] == [Decimal("180.00")]

        entry = LedgerEntry(
            account_id=item.account_id,
            date=FIRST,
            amount=Decimal("-180.00"),
            payee="Override payee monthly",
            source=EntrySource.IMPORTED,
            fitid="override-accept-1",
        )
        session.add(entry)
        await session.flush()
        pending = await repo.get_pending_occurrence(session, item.id)
        assert pending is not None
        await repo.create_occurrence_link(
            session,
            ledger_entry_id=entry.id,
            occurrence_id=pending.id,
            source=LinkSource.AUTO.value,
            status=LinkStatus.PROPOSED.value,
        )
        await session.commit()

        proposed = await services.reconciliation_for_entry(session, entry)
        assert proposed is not None
        assert proposed.scheduled_amount == "180.00"
        batch = await services.reconciliations_for_entries(session, [entry.id])
        assert batch[entry.id].scheduled_amount == "180.00"

        await services.accept_occurrence_link(session, entry)
        await session.refresh(pending)
        assert pending.status == OccurrenceStatus.ENTERED
        assert pending.scheduled_amount == Decimal("180.00")
        assert await _override_map(session, item.id) == {}
        accepted = await services.reconciliation_for_entry(session, entry)
        assert accepted is not None
        assert accepted.scheduled_amount == "180.00"


async def test_reporting_views_read_the_effective_and_recorded_amounts() -> None:
    async with SessionFactory() as session:
        item = await _bill(session)
        await repo.set_override(session, item.id, FIRST, Decimal("150.00"))
        await session.commit()
        await services.skip_recurring(session, item, "earliest", clock.today())
        await repo.set_override(session, item.id, _month(1), Decimal("175.00"))
        await session.commit()

        recurring = (
            (
                await session.execute(
                    text(
                        "SELECT due_date, scheduled_amount_cents "
                        "FROM agent_reporting_recurring_items "
                        "WHERE recurring_item_id = :id"
                    ),
                    {"id": item.id},
                )
            )
            .mappings()
            .one()
        )
        occurrences = (
            (
                await session.execute(
                    text(
                        "SELECT due_date, signed_amount_cents, occurrence_status "
                        "FROM agent_reporting_recurring_occurrences "
                        "WHERE recurring_item_id = :id ORDER BY seq"
                    ),
                    {"id": item.id},
                )
            )
            .mappings()
            .all()
        )

    assert recurring["due_date"] == _month(1).isoformat()
    assert recurring["scheduled_amount_cents"] == 17500
    assert [
        (o["due_date"], o["signed_amount_cents"], o["occurrence_status"])
        for o in occurrences
    ] == [
        (FIRST.isoformat(), -15000, "skipped"),
        (_month(1).isoformat(), -17500, "pending"),
    ]


async def test_override_rows_cascade_with_their_series() -> None:
    async with SessionFactory() as session:
        item = await _bill(session)
        await repo.set_override(session, item.id, _month(1), Decimal("80.00"))
        await session.commit()
        await session.execute(
            text("DELETE FROM recurring_occurrences WHERE item_id = :id"),
            {"id": item.id},
        )
        await session.execute(
            text("DELETE FROM recurring_items WHERE id = :id"), {"id": item.id}
        )
        await session.commit()
        remaining = (
            await session.execute(select(RecurringOccurrenceOverride))
        ).scalars()
        assert list(remaining) == []
        assert (
            await session.execute(
                select(RecurringOccurrence).where(
                    RecurringOccurrence.item_id == item.id
                )
            )
        ).first() is None


async def _grid_row(session, item: RecurringItem):
    occurrence = await repo.get_pending_occurrence(session, item.id)
    return services.compose_series(
        item,
        "payee",
        None,
        occurrence,
        clock.today(),
        overrides=await _override_map(session, item.id),
    )


async def test_deleting_an_account_with_a_series_cascades(client) -> None:
    """Deleting an account that owns a series removes the series, its
    occurrences, their links and its overrides (#0325; midinero #0258 does not
    reproduce here because the baseline declares the cascade)."""
    async with SessionFactory() as session:
        item = await _bill(session)
        await repo.set_override(session, item.id, _month(1), Decimal("80.00"))
        await session.commit()
        await services.enter_recurring(
            session,
            item,
            account_id=item.account_id,
            entry_date=FIRST,
            amount="120.00",
            payee_id=item.payee_id,
            memo=None,
            check_num=None,
        )
        account_id, item_id = item.account_id, item.id

    resp = await client.delete(f"/api/accounts/{account_id}")
    assert resp.status_code == 204, resp.text

    async with SessionFactory() as session:
        for table, column, value in (
            ("recurring_items", "id", item_id),
            ("recurring_occurrences", "item_id", item_id),
            ("recurring_occurrence_overrides", "item_id", item_id),
            ("ledger_entries", "account_id", account_id),
        ):
            count = (
                await session.execute(
                    text(f"SELECT count(*) FROM {table} WHERE {column} = :v"),
                    {"v": value},
                )
            ).scalar_one()
            assert count == 0, table
        links = (
            await session.execute(text("SELECT count(*) FROM ledger_occurrence_links"))
        ).scalar_one()
        assert links == 0


# ---- occurrence API (#0319) ---------------------------------------------------


async def _bill_id(**kwargs) -> tuple[int, Decimal]:
    async with SessionFactory() as session:
        item = await _bill(session, **kwargs)
        return item.id, item.amount


async def test_list_occurrences_returns_the_next_24_from_the_pending_one(
    client,
) -> None:
    item_id, _ = await _bill_id()
    async with SessionFactory() as session:
        await repo.set_override(session, item_id, _month(2), Decimal("180.00"))
        await session.commit()

    resp = await client.get(f"/api/recurring/{item_id}/occurrences")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["series_amount"] == "120.00"
    rows = body["occurrences"]
    assert [row["due_date"] for row in rows] == [
        _month(n).isoformat() for n in range(24)
    ]
    assert [row["pending"] for row in rows] == [True] + [False] * 23
    assert rows[2] == {
        "due_date": _month(2).isoformat(),
        "amount": "180.00",
        "overridden": True,
        "pending": False,
    }
    assert {row["amount"] for i, row in enumerate(rows) if i != 2} == {"120.00"}

    short = await client.get(f"/api/recurring/{item_id}/occurrences?count=3")
    assert len(short.json()["occurrences"]) == 3
    too_many = await client.get(f"/api/recurring/{item_id}/occurrences?count=25")
    assert too_many.status_code == 422


async def test_a_finite_series_lists_only_the_occurrences_it_has_left(
    client,
) -> None:
    item_id, _ = await _bill_id(remaining_count=3)
    resp = await client.get(f"/api/recurring/{item_id}/occurrences")
    assert [row["due_date"] for row in resp.json()["occurrences"]] == [
        _month(n).isoformat() for n in range(3)
    ]


async def test_put_occurrences_sets_and_clears_in_one_batch(client) -> None:
    item_id, _ = await _bill_id()
    resp = await client.put(
        f"/api/recurring/{item_id}/occurrences",
        json={
            "overrides": [
                {"due_date": FIRST.isoformat(), "amount": "150.00"},
                {"due_date": _month(3).isoformat(), "amount": "99.5"},
            ]
        },
    )
    assert resp.status_code == 200, resp.text
    rows = resp.json()["occurrences"]
    assert (rows[0]["amount"], rows[0]["overridden"]) == ("150.00", True)
    assert (rows[3]["amount"], rows[3]["overridden"]) == ("99.50", True)

    # Null clears one; the series amount clears another rather than restating it.
    resp = await client.put(
        f"/api/recurring/{item_id}/occurrences",
        json={
            "overrides": [
                {"due_date": FIRST.isoformat(), "amount": None},
                {"due_date": _month(3).isoformat(), "amount": "120"},
            ]
        },
    )
    assert resp.status_code == 200, resp.text
    assert not any(row["overridden"] for row in resp.json()["occurrences"])
    async with SessionFactory() as session:
        assert await _override_map(session, item_id) == {}

    # The grid row and forecast see the pending occurrence's override.
    await client.put(
        f"/api/recurring/{item_id}/occurrences",
        json={"overrides": [{"due_date": FIRST.isoformat(), "amount": "150.00"}]},
    )
    grid = await client.get(f"/api/recurring/{item_id}")
    assert grid.json()["scheduled_amount"] == "150.00"


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        ({"amount": "0"}, "positive"),
        ({"amount": "-5.00"}, "positive"),
        ({"amount": "1.005"}, "two decimal places"),
        ({"amount": "abc"}, "not a decimal"),
        ({"amount": "NaN"}, "positive"),
        ({"due_date_offset": 1}, "not one of"),
        ({"due_date_months": 24}, "not one of"),
    ],
)
async def test_put_occurrences_refuses_an_invalid_batch_and_writes_nothing(
    client, edit: dict, message: str
) -> None:
    item_id, _ = await _bill_id()
    due = FIRST + timedelta(days=edit.get("due_date_offset", 0))
    if "due_date_months" in edit:
        due = _month(edit["due_date_months"])
    resp = await client.put(
        f"/api/recurring/{item_id}/occurrences",
        json={
            "overrides": [
                {"due_date": _month(1).isoformat(), "amount": "80.00"},
                {"due_date": due.isoformat(), "amount": edit.get("amount", "10")},
            ]
        },
    )
    assert resp.status_code == 400
    assert message in resp.json()["detail"]
    async with SessionFactory() as session:
        assert await _override_map(session, item_id) == {}


async def test_put_occurrences_refuses_a_repeated_date(client) -> None:
    item_id, _ = await _bill_id()
    resp = await client.put(
        f"/api/recurring/{item_id}/occurrences",
        json={
            "overrides": [
                {"due_date": FIRST.isoformat(), "amount": "80.00"},
                {"due_date": FIRST.isoformat(), "amount": "90.00"},
            ]
        },
    )
    assert resp.status_code == 400
    assert "more than once" in resp.json()["detail"]


async def test_occurrence_routes_404_for_an_unknown_series(client) -> None:
    assert (await client.get("/api/recurring/999999/occurrences")).status_code == 404
    put = await client.put(
        "/api/recurring/999999/occurrences",
        json={"overrides": [{"due_date": FIRST.isoformat(), "amount": "1.00"}]},
    )
    assert put.status_code == 404
    impact = await client.get(
        "/api/recurring/999999/override-impact",
        params={"next_date": FIRST.isoformat(), "frequency": "monthly"},
    )
    assert impact.status_code == 404


async def test_override_impact_counts_what_a_schedule_change_would_discard(
    client,
) -> None:
    item_id, _ = await _bill_id()
    async with SessionFactory() as session:
        await repo.set_override(session, item_id, FIRST, Decimal("150.00"))
        await repo.set_override(session, item_id, _month(3), Decimal("80.00"))
        await session.commit()
    url = f"/api/recurring/{item_id}/override-impact"

    same = await client.get(
        url, params={"next_date": FIRST.isoformat(), "frequency": "monthly"}
    )
    assert same.json() == {"discarded_count": 0, "discarded_dates": []}

    shifted = await client.get(
        url, params={"next_date": _month(1).isoformat(), "frequency": "monthly"}
    )
    assert shifted.json() == {
        "discarded_count": 1,
        "discarded_dates": [FIRST.isoformat()],
    }

    shortened = await client.get(
        url,
        params={
            "next_date": FIRST.isoformat(),
            "frequency": "monthly",
            "remaining_count": 2,
        },
    )
    assert shortened.json()["discarded_dates"] == [_month(3).isoformat()]

    bad = await client.get(
        url, params={"next_date": FIRST.isoformat(), "frequency": "x"}
    )
    assert bad.status_code == 400
    # A preview never writes.
    async with SessionFactory() as session:
        assert len(await _override_map(session, item_id)) == 2


# ---- reconciliation and the grid read the effective amount (#0321) ------


async def _imported(session, item: RecurringItem, amount: str, fitid: str):
    entry = LedgerEntry(
        account_id=item.account_id,
        date=FIRST,
        amount=Decimal(amount),
        payee="Override payee monthly",
        source=EntrySource.IMPORTED,
        fitid=fitid,
    )
    session.add(entry)
    await session.flush()
    return entry


async def test_import_matching_proposes_against_the_overridden_amount() -> None:
    """A bank line for the real, larger bill is outside AMOUNT_TOLERANCE of the
    series amount but matches the amount the user said the bill would be."""
    async with SessionFactory() as session:
        item = await _bill(session)
        without = await _imported(session, item, "-250.00", "override-match-1")
        await services.propose_links_for_entries(session, item.account_id, [without])
        await session.commit()
        assert await services.reconciliation_for_entry(session, without) is None

        await repo.set_override(session, item.id, FIRST, Decimal("250.00"))
        await session.commit()
        await services.propose_links_for_entries(session, item.account_id, [without])
        await session.commit()
        proposed = await services.reconciliation_for_entry(session, without)
        assert proposed is not None
        assert proposed.status == "proposed"
        assert proposed.scheduled_amount == "250.00"


async def test_ledger_super_row_and_grid_carry_the_effective_amount(client) -> None:
    async with SessionFactory() as session:
        item = await _bill(session)
        await repo.set_override(session, item.id, FIRST, Decimal("180.00"))
        entry = await _imported(session, item, "-180.00", "override-match-2")
        await services.propose_links_for_entries(session, item.account_id, [entry])
        await session.commit()
        item_id, account_id, entry_id = item.id, item.account_id, entry.id

    row = (await client.get(f"/api/recurring/{item_id}")).json()
    assert (row["amount"], row["scheduled_amount"]) == ("120.00", "180.00")
    assert row["amount_overridden"] is True

    ledger = (await client.get(f"/api/accounts/{account_id}/ledger")).json()
    entries = {e["id"]: e for e in ledger["entries"]}
    assert entries[entry_id]["reconciliation"]["scheduled_amount"] == "180.00"


async def test_reporting_exposes_overrides_and_the_overridden_next_amount() -> None:
    """The curated views show each override beside its series (#0322)."""
    async with SessionFactory() as session:
        item = await _bill(session)
        await repo.set_override(session, item.id, FIRST, Decimal("150.00"))
        await repo.set_override(session, item.id, _month(2), Decimal("80.00"))
        await session.commit()
        overrides = (
            (
                await session.execute(
                    text(
                        "SELECT due_date, signed_amount_cents, "
                        "series_signed_amount_cents, recurring_kind, payee FROM "
                        "agent_reporting_recurring_amount_overrides "
                        "WHERE recurring_item_id = :id ORDER BY due_date"
                    ),
                    {"id": item.id},
                )
            )
            .mappings()
            .all()
        )
        flag_sql = text(
            "SELECT next_amount_overridden FROM agent_reporting_recurring_items "
            "WHERE recurring_item_id = :id"
        )
        flag = (await session.execute(flag_sql, {"id": item.id})).scalar_one()
        await services.skip_recurring(session, item, "earliest", clock.today())
        flag_after_skip = (
            await session.execute(flag_sql, {"id": item.id})
        ).scalar_one()

    assert [
        (
            o["due_date"],
            o["signed_amount_cents"],
            o["series_signed_amount_cents"],
            o["recurring_kind"],
        )
        for o in overrides
    ] == [
        (FIRST.isoformat(), -15000, -12000, "bill"),
        (_month(2).isoformat(), -8000, -12000, "bill"),
    ]
    assert flag == 1
    assert flag_after_skip == 0


async def test_the_agent_reads_the_override_views_through_the_authorizer() -> None:
    """The new relation is reachable on the agent's own read-only connection,
    and the override table behind it is not (#0322)."""
    async with SessionFactory() as session:
        item = await _bill(session)
        await repo.set_override(session, item.id, _month(1), Decimal("80.00"))
        await session.commit()
    settings = Settings(
        _env_file=None, database_url=os.environ["MIDINERO_DATABASE_URL"]
    )
    allowed = json.loads(
        await execute_financial_query(
            settings,
            "SELECT signed_amount_cents FROM "
            "agent_reporting_recurring_amount_overrides LIMIT 10",
        )
    )
    assert allowed["rows"] == [[-8000]]
    with pytest.raises(FinancialQueryError, match="not part of the reporting"):
        await execute_financial_query(
            settings, "SELECT amount FROM recurring_occurrence_overrides LIMIT 10"
        )


# ---- Money re-import precedence (#0323) --------------------------------


def _money_row(next_due: date, amount: str = "120.00") -> MoneySeriesRow:
    return MoneySeriesRow(
        kind="bill",
        payee="Override Money Power",
        amount=amount,
        frequency="monthly",
        frequency_label="Monthly",
        next_due=next_due,
        last_posted=None,
        long_unpaid=False,
        money_account="Override Money Checking",
    )


async def _commit_money(row: MoneySeriesRow):
    services._MONEY_PARSE_CACHE["override-pid"] = ([row], [], {})
    async with SessionFactory() as session:
        return await services.commit_money_import(session, "override-pid")


async def _money_item_id() -> int:
    async with SessionFactory() as session:
        item = (
            await session.execute(select(RecurringItem).order_by(RecurringItem.id))
        ).scalar_one()
        return item.id


@pytest.mark.parametrize(
    "next_due,amount", [(FIRST, "120.00"), (FIRST, "180.00"), (_month(1), "120.00")]
)
async def test_refused_money_reimport_preserves_schedule_and_overrides(
    next_due, amount
):
    await _commit_money(_money_row(FIRST))
    item_id = await _money_item_id()
    async with SessionFactory() as session:
        await repo.set_override(session, item_id, FIRST, Decimal("180.00"))
        await repo.set_override(session, item_id, _month(2), Decimal("95.00"))
        await session.commit()
    with pytest.raises(services.MoneyAlreadyImported):
        await _commit_money(_money_row(next_due, amount))
    async with SessionFactory() as session:
        assert await _override_map(session, item_id) == {
            FIRST: Decimal("180.00"),
            _month(2): Decimal("95.00"),
        }
        item = await session.get(RecurringItem, item_id)
        assert item.amount == Decimal("120.00")
        assert item.next_date == FIRST


async def test_month_end_forecast_and_stored_chain_agree(monkeypatch) -> None:
    monkeypatch.setattr(clock, "today", lambda: date(2026, 1, 1))
    async with SessionFactory() as session:
        item = await _bill(session, remaining_count=4)
        await services.update_recurring(session, item, {"next_date": date(2026, 1, 31)})
        expected = [
            date(2026, 1, 31),
            date(2026, 2, 28),
            date(2026, 3, 31),
            date(2026, 4, 30),
        ]
        await services.set_occurrence_amounts(session, item, [(expected[2], "77.77")])
        for index, due in enumerate(expected):
            assert (
                await services.upcoming_occurrence_dates(session, item)
                == expected[index:]
            )
            result = await build_forecast(
                session, date(2026, 1, 1), date(2026, 5, 1), [item.account_id]
            )
            projected = [t for t in result.transactions if t.item_id == item.id]
            assert [t.due_date for t in projected] == expected[index:]
            pending = await repo.get_pending_occurrence(session, item.id)
            assert pending is not None and pending.due_date == due
            await services.update_recurring(
                session, item, {"next_date": due, "memo": "edited"}
            )
            assert item.anchor_day == 31
            await services.skip_recurring(session, item, "earliest", due)
        assert await repo.get_pending_occurrence(session, item.id) is None
        history = await repo.list_occurrences(session, item.id)
        assert history[2].scheduled_amount == Decimal("77.77")
        assert await _override_map(session, item.id) == {}


@pytest.mark.parametrize("count", [1, 3])
async def test_finite_skip_consumes_count_and_stops_forecast(count: int) -> None:
    async with SessionFactory() as session:
        item = await _bill(session, remaining_count=count)
        dates = await services.upcoming_occurrence_dates(session, item)
        await services.set_occurrence_amounts(session, item, [(dates[-1], "77.77")])
        for index in range(count):
            pending = await repo.get_pending_occurrence(session, item.id)
            assert pending is not None
            if index == 1:
                await services.enter_recurring(
                    session,
                    item,
                    account_id=item.account_id,
                    entry_date=pending.due_date,
                    amount="120.00",
                    payee_id=item.payee_id,
                    memo=None,
                    check_num=None,
                )
            else:
                await services.skip_recurring(session, item, "earliest", FIRST)
            assert item.remaining_count == count - index - 1
            assert list(await _projected(session, item)) == dates[index + 1 :]
        assert await repo.get_pending_occurrence(session, item.id) is None
        assert await _override_map(session, item.id) == {}
        assert (await repo.list_occurrences(session, item.id))[
            -1
        ].scheduled_amount == Decimal("77.77")
        await services.skip_recurring(session, item, "earliest", FIRST)
        assert item.remaining_count == 0
