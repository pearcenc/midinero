"""Integration tests for undoing an accepted occurrence link (bug #0428), and
for keeping one proposal per occurrence through import and Unmatch (#0440).

Unmatch is the inverse of Accept, and deleting a matched row releases its
occurrence instead of leaving it ``entered`` with nothing behind it. The first
test replays the 2026-10-31 production incident.
"""

from __future__ import annotations

import os
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
from conftest import delete_tables
from sqlalchemy import select

from app import clock, services
from app import repositories as repo
from app.db import SessionFactory
from app.main import app
from app.models import (
    EntrySource,
    LedgerEntry,
    LedgerOccurrenceLink,
    LinkStatus,
    OccurrenceStatus,
    RecurringItem,
    RecurringOccurrence,
)

_HAS_DB = bool(os.environ.get("MIDINERO_DATABASE_URL"))

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _HAS_DB, reason="MIDINERO_DATABASE_URL not set"),
]

_TABLES = (
    "ledger_entry_links",
    "ledger_occurrence_links",
    "recurring_occurrence_overrides",
    "recurring_occurrences",
    "recurring_items",
    "transfers",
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


# A stable mid-month anchor next month, as in the override tests (#0372).
_TODAY = clock.today()
FIRST = date(_TODAY.year + (_TODAY.month == 12), (_TODAY.month % 12) + 1, 15)


async def _series(
    session,
    *,
    amount: str = "60.00",
    frequency: str = "weekly",
    remaining_count: int | None = None,
) -> RecurringItem:
    account = await repo.create_account(
        session,
        name="Unmatch checking",
        kind="checking",
        institution_name=None,
        opening_balance=Decimal("1000.00"),
    )
    payee = await repo.create_payee(session, "Allowance transfer")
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


async def _imported(
    session, item: RecurringItem, *, amount: str, on: date, payee: str, fitid: str
) -> LedgerEntry:
    entry = LedgerEntry(
        account_id=item.account_id,
        date=on,
        amount=Decimal(amount),
        payee=payee,
        source=EntrySource.IMPORTED,
        fitid=fitid,
    )
    session.add(entry)
    await session.flush()
    return entry


async def _occurrences(session, item_id: int) -> list[RecurringOccurrence]:
    rows = await session.execute(
        select(RecurringOccurrence)
        .where(RecurringOccurrence.item_id == item_id)
        .order_by(RecurringOccurrence.seq)
        .execution_options(populate_existing=True)
    )
    return list(rows.scalars().all())


async def _state(session, item_id: int) -> list[tuple[int, date, str, int | None]]:
    return [
        (o.seq, o.due_date, o.status.value, o.ledger_entry_id)
        for o in await _occurrences(session, item_id)
    ]


async def _assert_no_orphans(session) -> None:
    """No occurrence is recorded as paid without a transaction behind it."""
    orphans = await session.execute(
        select(RecurringOccurrence.id).where(
            RecurringOccurrence.status == OccurrenceStatus.ENTERED,
            RecurringOccurrence.ledger_entry_id.is_(None),
        )
    )
    assert orphans.all() == []


async def _status(session, entry_id: int) -> str | None:
    out = await services.reconciliation_for_entry(
        session, await repo.get_ledger_entry(session, entry_id)
    )
    return None if out is None else out.status


async def test_incident_replay_unmatch_restores_the_right_rows_proposal() -> None:
    async with SessionFactory() as session:
        item = await _series(session)
        wrong = await _imported(
            session,
            item,
            amount="-60.00",
            on=FIRST - timedelta(days=2),
            payee="GREENLIGHT APP",
            fitid="unmatch-wrong",
        )
        right = await _imported(
            session,
            item,
            amount="-60.00",
            on=FIRST + timedelta(days=1),
            payee="TRANSFER TO PERSON",
            fitid="unmatch-right",
        )
        await services.propose_links_for_entries(
            session, item.account_id, [wrong, right]
        )
        await session.commit()
        # Only the closer row is proposed the one occurrence (#0440).
        assert await _status(session, wrong.id) is None
        assert await _status(session, right.id) == "proposed"

        # Matching the wrong row by hand takes the occurrence from the right one.
        await services.match_entry_to_series(session, wrong, item.id)
        assert await _status(session, wrong.id) == "proposed"
        assert await _status(session, right.id) is None
        await services.accept_occurrence_link(session, wrong)
        week = FIRST + timedelta(days=7)
        assert await _state(session, item.id) == [
            (0, FIRST, "entered", wrong.id),
            (1, week, "pending", None),
        ]

        await services.unmatch_occurrence_link(session, wrong)
        await session.refresh(item)
        assert item.next_date == FIRST
        assert await _state(session, item.id) == [(0, FIRST, "pending", None)]
        assert await _status(session, wrong.id) is None
        assert await _status(session, right.id) == "proposed"

        await services.accept_occurrence_link(
            session, await repo.get_ledger_entry(session, right.id)
        )
        await session.refresh(item)
        assert item.next_date == week
        assert await _state(session, item.id) == [
            (0, FIRST, "entered", right.id),
            (1, week, "pending", None),
        ]
        await _assert_no_orphans(session)


async def test_unmatch_restores_the_override_and_remaining_count() -> None:
    async with SessionFactory() as session:
        item = await _series(
            session, amount="120.00", frequency="monthly", remaining_count=3
        )
        await repo.set_override(session, item.id, FIRST, Decimal("180.00"))
        entry = await _imported(
            session, item, amount="-180.00", on=FIRST, payee="Bill", fitid="u-ov"
        )
        await services.propose_links_for_entries(session, item.account_id, [entry])
        await session.commit()
        await services.accept_occurrence_link(session, entry)
        await session.refresh(item)
        assert item.remaining_count == 2
        assert FIRST not in (await repo.override_amounts(session, [item.id])).get(
            item.id, {}
        )

        await services.unmatch_occurrence_link(session, entry)
        await session.refresh(item)
        assert item.remaining_count == 3
        overrides = (await repo.override_amounts(session, [item.id]))[item.id]
        assert overrides[FIRST] == Decimal("180.00")
        [occurrence] = await _occurrences(session, item.id)
        assert occurrence.status == OccurrenceStatus.PENDING
        assert occurrence.scheduled_amount is None


async def test_unmatch_refuses_an_older_payment_until_later_ones_are_undone() -> None:
    async with SessionFactory() as session:
        item = await _series(session)
        first = await _imported(
            session, item, amount="-60.00", on=FIRST, payee="T", fitid="u-1"
        )
        await services.propose_links_for_entries(session, item.account_id, [first])
        await session.commit()
        await services.accept_occurrence_link(session, first)
        second = await _imported(
            session,
            item,
            amount="-60.00",
            on=FIRST + timedelta(days=7),
            payee="T",
            fitid="u-2",
        )
        await services.propose_links_for_entries(session, item.account_id, [second])
        await session.commit()
        await services.accept_occurrence_link(session, second)

        with pytest.raises(ValueError, match="later Allowance transfer payment"):
            await services.unmatch_occurrence_link(session, first)
        # The refusal changed nothing.
        assert [o.status.value for o in await _occurrences(session, item.id)] == [
            "entered",
            "entered",
            "pending",
        ]

        await services.unmatch_occurrence_link(session, second)
        await services.unmatch_occurrence_link(session, first)
        assert await _state(session, item.id) == [(0, FIRST, "pending", None)]


async def test_unmatch_reproposes_rows_that_pointed_at_the_successor() -> None:
    async with SessionFactory() as session:
        item = await _series(session)
        wrong = await _imported(
            session, item, amount="-60.00", on=FIRST, payee="X", fitid="u-w"
        )
        await services.propose_links_for_entries(session, item.account_id, [wrong])
        await session.commit()
        await services.accept_occurrence_link(session, wrong)
        [_, successor] = await _occurrences(session, item.id)

        # One row already rejected for the successor, one proposed for it.
        declined = await _imported(
            session,
            item,
            amount="-60.00",
            on=FIRST - timedelta(days=3),
            payee="Z",
            fitid="u-d",
        )
        await services.propose_links_for_entries(session, item.account_id, [declined])
        await session.commit()
        await services.reject_occurrence_link(session, declined)
        later = await _imported(
            session,
            item,
            amount="-60.00",
            on=FIRST + timedelta(days=1),
            payee="Y",
            fitid="u-l",
        )
        await services.propose_links_for_entries(session, item.account_id, [later])
        await session.commit()

        await services.unmatch_occurrence_link(session, wrong)
        [reopened] = await _occurrences(session, item.id)
        links = (
            (
                await session.execute(
                    select(LedgerOccurrenceLink).where(
                        LedgerOccurrenceLink.occurrence_id == successor.id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert links == []
        ctx = await repo.get_current_reconciliation(session, later.id)
        assert ctx is not None
        assert (ctx[0].status, ctx[1].id) == (LinkStatus.PROPOSED, reopened.id)


async def _proposed_on(session, occurrence_id: int) -> list[int]:
    """The entries holding a proposed link on one occurrence."""
    rows = await session.execute(
        select(LedgerOccurrenceLink.ledger_entry_id)
        .where(
            LedgerOccurrenceLink.occurrence_id == occurrence_id,
            LedgerOccurrenceLink.status == LinkStatus.PROPOSED,
        )
        .execution_options(populate_existing=True)
    )
    return list(rows.scalars().all())


async def _row(session, item: RecurringItem, days: int, fitid: str) -> LedgerEntry:
    return await _imported(
        session,
        item,
        amount="-60.00",
        on=FIRST + timedelta(days=days),
        payee="Allowance transfer",
        fitid=fitid,
    )


async def test_two_identical_rows_in_one_import_share_no_occurrence() -> None:
    async with SessionFactory() as session:
        item = await _series(session)
        first = await _row(session, item, 0, "same-1")
        second = await _row(session, item, 0, "same-2")
        await services.propose_links_for_entries(
            session, item.account_id, [second, first]
        )
        await session.commit()
        [occurrence] = await _occurrences(session, item.id)
        assert await _proposed_on(session, occurrence.id) == [first.id]
        assert await _status(session, second.id) is None


async def test_the_loser_in_one_import_falls_back_to_its_next_best_bill() -> None:
    async with SessionFactory() as session:
        item = await _series(session)
        payee = await repo.create_payee(session, "Chores payout")
        other = await services.create_recurring(
            session,
            kind="bill",
            payee_id=payee.id,
            account_id=item.account_id,
            amount="60.00",
            frequency="monthly",
            next_date=FIRST + timedelta(days=3),
            remaining_count=None,
            memo=None,
        )
        near = await _row(session, item, 0, "near")
        far = await _row(session, item, 2, "far")
        await services.propose_links_for_entries(session, item.account_id, [far, near])
        await session.commit()
        [mine] = await _occurrences(session, item.id)
        [theirs] = await _occurrences(session, other.id)
        assert await _proposed_on(session, mine.id) == [near.id]
        assert await _proposed_on(session, theirs.id) == [far.id]


async def test_a_later_import_takes_the_occurrence_only_with_a_higher_score() -> None:
    async with SessionFactory() as session:
        item = await _series(session)
        [occurrence] = await _occurrences(session, item.id)
        held = await _row(session, item, 3, "held")
        await services.propose_links_for_entries(session, item.account_id, [held])
        await session.commit()

        weaker = await _row(session, item, 5, "weaker")
        await services.propose_links_for_entries(session, item.account_id, [weaker])
        await session.commit()
        assert await _proposed_on(session, occurrence.id) == [held.id]
        assert await _status(session, weaker.id) is None

        closer = await _row(session, item, 0, "closer")
        await services.propose_links_for_entries(session, item.account_id, [closer])
        await session.commit()
        assert await _proposed_on(session, occurrence.id) == [closer.id]
        # The old holder lost it and had nothing else to fall back to.
        assert await _status(session, held.id) is None


async def test_unmatch_gives_the_occurrence_back_to_one_row() -> None:
    async with SessionFactory() as session:
        item = await _series(session)
        [occurrence] = await _occurrences(session, item.id)
        rows = []
        for days, fitid in ((3, "u3"), (2, "u2"), (1, "u1")):
            rows.append(await _row(session, item, days, fitid))
            await services.propose_links_for_entries(
                session, item.account_id, [rows[-1]]
            )
            await session.commit()
        farthest, middle, closest = rows
        assert await _proposed_on(session, occurrence.id) == [closest.id]

        await services.accept_occurrence_link(session, closest)
        await services.unmatch_occurrence_link(session, closest)
        # Both rows that lost it compete again, and the closer one wins.
        assert await _proposed_on(session, occurrence.id) == [middle.id]
        assert await _status(session, farthest.id) is None
        assert await _status(session, closest.id) is None


async def test_unmatch_restores_a_hand_picked_proposal_first() -> None:
    async with SessionFactory() as session:
        item = await _series(session)
        [occurrence] = await _occurrences(session, item.id)
        exact = await _row(session, item, 0, "exact")
        picked = await _row(session, item, 4, "picked")
        accepted = await _row(session, item, 5, "accepted")
        await services.propose_links_for_entries(session, item.account_id, [exact])
        await session.commit()
        await services.match_entry_to_series(session, picked, item.id)
        await services.match_entry_to_series(session, accepted, item.id)
        assert await _proposed_on(session, occurrence.id) == [accepted.id]

        await services.accept_occurrence_link(session, accepted)
        await services.unmatch_occurrence_link(session, accepted)
        # The user's earlier pick comes back over the matcher's better score.
        assert await _proposed_on(session, occurrence.id) == [picked.id]
        ctx = await repo.get_current_reconciliation(session, picked.id)
        assert ctx is not None and ctx[0].source.value == "manual"
        assert await _status(session, exact.id) is None


async def test_deleting_the_matched_row_reopens_the_occurrence() -> None:
    async with SessionFactory() as session:
        item = await _series(session)
        wrong = await _imported(
            session, item, amount="-60.00", on=FIRST, payee="W", fitid="u-del-w"
        )
        right = await _imported(
            session,
            item,
            amount="-60.00",
            on=FIRST + timedelta(days=1),
            payee="R",
            fitid="u-del-r",
        )
        await services.propose_links_for_entries(
            session, item.account_id, [wrong, right]
        )
        await session.commit()
        await services.accept_occurrence_link(session, wrong)

        await services.delete_ledger_entry(session, wrong)
        await _assert_no_orphans(session)
        assert await _state(session, item.id) == [(0, FIRST, "pending", None)]
        assert await _status(session, right.id) == "proposed"


async def test_deleting_an_older_matched_row_marks_its_occurrence_skipped() -> None:
    async with SessionFactory() as session:
        item = await _series(session)
        rows = []
        for n in range(2):
            row = await _imported(
                session,
                item,
                amount="-60.00",
                on=FIRST + timedelta(days=7 * n),
                payee="T",
                fitid=f"u-old-{n}",
            )
            await services.propose_links_for_entries(session, item.account_id, [row])
            await session.commit()
            await services.accept_occurrence_link(session, row)
            rows.append(row)

        await services.delete_ledger_entry(session, rows[0])
        await _assert_no_orphans(session)
        week, fortnight = FIRST + timedelta(days=7), FIRST + timedelta(days=14)
        assert await _state(session, item.id) == [
            (0, FIRST, "skipped", None),
            (1, week, "entered", rows[1].id),
            (2, fortnight, "pending", None),
        ]


async def test_deleting_a_recorded_payment_reopens_its_occurrence() -> None:
    async with SessionFactory() as session:
        item = await _series(session, amount="40.00", frequency="monthly")
        await services.enter_recurring(
            session,
            item,
            account_id=item.account_id,
            entry_date=FIRST,
            amount="40.00",
            payee_id=item.payee_id,
            memo=None,
            check_num=None,
        )
        [entered, _] = await _occurrences(session, item.id)
        entry = await repo.get_ledger_entry(session, entered.ledger_entry_id)

        await services.delete_ledger_entry(session, entry)
        await _assert_no_orphans(session)
        assert await _state(session, item.id) == [(0, FIRST, "pending", None)]


async def test_unmatch_route(client) -> None:
    async with SessionFactory() as session:
        item = await _series(session)
        entry = await _imported(
            session, item, amount="-60.00", on=FIRST, payee="T", fitid="u-api"
        )
        await services.propose_links_for_entries(session, item.account_id, [entry])
        await session.commit()
        await services.accept_occurrence_link(session, entry)
        account_id, entry_id = item.account_id, entry.id

    url = f"/api/accounts/{account_id}/ledger/{entry_id}/reconcile/unmatch"
    response = await client.post(url)
    assert response.status_code == 200
    assert response.json()["reconciliation"] is None

    again = await client.post(url)
    assert again.status_code == 400
    assert again.json()["detail"] == "no accepted match to undo"
