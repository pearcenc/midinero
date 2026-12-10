"""Budget API reconciliation against one disposable SQLite file (#0366)."""

from datetime import date
from decimal import Decimal

import httpx
import pytest
from conftest import delete_tables

from app import clock, services
from app import repositories as repo
from app.db import SessionFactory, engine
from app.main import app
from app.models import EntryKind

_TABLES = (
    "ledger_occurrence_links",
    "ledger_entry_links",
    "recurring_occurrence_overrides",
    "recurring_occurrences",
    "recurring_items",
    "ledger_import_overrides",
    "transfers",
    "ledger_entries",
    "imports",
    "import_batches",
    "account_identifiers",
    "accounts",
    "payees",
    "labels",
)
pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean():
    async def delete():
        async with SessionFactory() as session:
            await delete_tables(session, _TABLES)
            await session.commit()
        await engine.dispose()

    await delete()
    yield
    await delete()


@pytest.fixture
async def client():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


async def test_budget_reconciles_current_plan_historical_actuals_and_card_transfers(
    client, monkeypatch
) -> None:
    monkeypatch.setattr(clock, "today", lambda: date(2026, 1, 31))
    async with SessionFactory() as session:
        account = await repo.create_account(
            session, name="Synthetic checking", kind="checking", institution_name=None
        )
        card = await repo.create_account(
            session, name="Synthetic card", kind="credit", institution_name=None
        )
        card.statement_close_day, card.payment_due_day = 15, 5
        card.statement_balance = Decimal("-400.00")
        card.statement_balance_asof = date(2026, 1, 15)
        label = await repo.create_label(session, "Household")
        await repo.create_label(session, "Unused label")
        payee = await repo.create_payee(session, "Synthetic merchant")
        await session.commit()

        async def series(amount, **kwargs):
            values = {
                "kind": "bill",
                "payee_id": payee.id,
                "account_id": account.id,
                "amount": amount,
                "frequency": "monthly",
                "next_date": date(2026, 1, 31),
                "remaining_count": None,
                "memo": None,
                "label_id": label.id,
            }
            return await services.create_recurring(session, **(values | kwargs))

        await series("100.00")
        await series("2000.00", kind="deposit", label_id=None)
        once = await series("50.00", frequency="once", label_id=None)
        finite = await series("25.00", remaining_count=2)
        await services.set_occurrence_amounts(
            session, finite, [(date(2026, 2, 28), "35.00")]
        )
        inactive = await series("9999.00")
        await services.delete_recurring(session, inactive)
        for amount, account_id, label_id in [
            ("-20.00", account.id, label.id),
            ("-30.00", card.id, label.id),
            ("-7.00", account.id, None),
            ("5.00", card.id, label.id),
            ("2000.00", account.id, None),
        ]:
            entry = await services.create_ledger_entry(
                session,
                account_id,
                services.build_edit(
                    date(2025, 12, 31), amount, "Synthetic", None, None
                ),
                label_id=label_id,
            )
            assert entry.label_id == label_id
            await session.commit()
        # Card payoff cash movement is a transfer; its two legs are not actual spending/income.
        await services.create_ledger_entry(
            session,
            account.id,
            services.build_edit(date(2025, 12, 15), "999.00", "Transfer", None, None),
            kind=EntryKind.TRANSFER,
            to_account_id=card.id,
        )
        # A future register transaction is forecast input, not a recurring plan.
        await services.create_ledger_entry(
            session,
            account.id,
            services.build_edit(
                date(2026, 2, 5), "-777.00", "Future purchase", None, None
            ),
        )
    response = await client.get(
        "/api/budget", params={"start": "2025-12-01", "end": "2025-12-31"}
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert (data["as_of"], data["reference_start"], data["reference_end"]) == (
        "2026-01-31",
        "2026-01-31",
        "2027-01-30",
    )
    assert data["basis"] == "current_plan_scaled_by_days"
    assert data["refund_policy"] == "positive_refunds_are_inflows"
    assert data["outflows"] == {
        "planned": "107.01",
        "actual": "57.00",
        "variance": "-50.01",
    }
    assert data["inflows"] == {
        "planned": "2038.36",
        "actual": "2005.00",
        "variance": "-33.36",
    }
    rows = {(row["direction"], row["label_id"]): row for row in data["rows"]}
    assert rows["outflow", label.id]["actual_count"] == 2
    assert rows["outflow", label.id]["actual"] == "50.00"
    assert rows["inflow", label.id]["actual"] == "5.00"
    assert rows["outflow", None]["label_name"] == "Unlabelled"
    assert sum(
        Decimal(row["planned"]) for row in data["rows"] if row["direction"] == "outflow"
    ) == Decimal(data["outflows"]["planned"])
    exceptions = {row["item_id"]: row for row in data["exceptions"]}
    assert exceptions[finite.id]["reference_amount"] == "60.00"
    assert exceptions[finite.id]["reference_occurrences"] == 2
    assert exceptions[once.id]["reasons"] == ["one_time"]
    assert data["one_time"] == [
        {
            "item_id": once.id,
            "label_id": None,
            "payee": "Synthetic merchant",
            "direction": "outflow",
            "due_date": "2026-01-31",
            "amount": "50.00",
        }
    ]
    for row in data["rows"]:
        drill = await client.get(
            "/api/ledger/search",
            params={
                "date_from": data["start"],
                "date_to": data["end"],
                "label_scope": row["label_id"]
                if row["label_id"] is not None
                else "unlabelled",
                "budget_direction": row["direction"],
                "limit": 1,
            },
        )
        assert drill.status_code == 200, drill.text
        assert drill.json()["total_matches"] == row["actual_count"]
        assert abs(Decimal(drill.json()["total_sum"])) == Decimal(row["actual"])
    filtered = await client.get(
        "/api/budget",
        params={"start": data["start"], "end": data["end"], "label": label.id},
    )
    assert filtered.status_code == 200
    assert all(row["label_id"] == label.id for row in filtered.json()["rows"])
    assert filtered.json()["outflows"]["actual"] == "50.00"
    assert (
        filtered.json()["outflows"]["planned"] == rows["outflow", label.id]["planned"]
    )
    # Derivation is read-only: counts, pending dates and amount overrides remain intact.
    async with SessionFactory() as session:
        item = await repo.get_recurring(session, finite.id)
        assert item.remaining_count == 2
        assert (await repo.get_pending_occurrence(session, finite.id)).due_date == date(
            2026, 1, 31
        )
        assert (
            await repo.get_occurrence_override(session, finite.id, date(2026, 2, 28))
        ).amount == Decimal("35.00")


async def test_budget_route_rejects_reversed_and_resolves_missing_dates(client) -> None:
    response = await client.get(
        "/api/budget", params={"start": "2026-02-01", "end": "2026-01-01"}
    )
    assert response.status_code == 400
    resolved = await client.get("/api/budget")
    assert resolved.status_code == 200
    assert (
        resolved.json()["start"] == resolved.json()["end"] == resolved.json()["as_of"]
    )


async def test_all_time_budget_uses_oldest_ledger_date_through_local_today(
    client, monkeypatch
) -> None:
    monkeypatch.setattr(clock, "today", lambda: date(2026, 10, 16))
    async with SessionFactory() as session:
        account = await repo.create_account(
            session, name="Synthetic", kind="checking", institution_name=None
        )
        for due, amount in [
            (date(2020, 1, 2), "-12.34"),
            (date(2027, 1, 1), "-999.00"),
        ]:
            await services.create_ledger_entry(
                session,
                account.id,
                services.build_edit(due, amount, "Synthetic", None, None),
            )
    response = await client.get("/api/budget")
    assert response.status_code == 200, response.text
    assert (response.json()["start"], response.json()["end"]) == (
        "2020-01-02",
        "2026-10-16",
    )
    assert response.json()["outflows"]["actual"] == "12.34"
    explicit = await client.get("/api/budget", params={"end": "2019-12-31"})
    assert explicit.json()["start"] == explicit.json()["end"] == "2019-12-31"
