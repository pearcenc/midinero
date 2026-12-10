"""Synthetic single-label workflows through the real SQLite API (#0375/#0376)."""

from datetime import date
from decimal import Decimal

import httpx
import pytest
from conftest import delete_tables

from app.db import Base, SessionFactory, engine
from app.main import app
from app.models import EntryKind, EntrySource, LedgerEntry


@pytest.fixture(autouse=True)
async def clean_labels_database():
    async with SessionFactory() as session:
        await delete_tables(
            session, set(Base.metadata.tables) - {"application_settings"}
        )
        await session.commit()
    yield
    await engine.dispose()


@pytest.fixture
async def client():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


async def _account(client: httpx.AsyncClient) -> int:
    response = await client.post(
        "/api/accounts",
        json={
            "name": "Synthetic checking",
            "kind": "checking",
            "opening_balance": "1000.00",
        },
    )
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


async def _label(client: httpx.AsyncClient, name: str) -> int:
    response = await client.post("/api/labels", json={"name": name})
    assert response.status_code in {200, 201}, response.text
    return int(response.json()["id"])


async def test_label_catalog_assignment_replacement_clearing_and_usage(
    client: httpx.AsyncClient,
) -> None:
    account = await _account(client)
    first = await _label(client, "Household")
    assert await _label(client, "HOUSEHOLD") == first
    second = await _label(client, "Travel")
    created = await client.post(
        f"/api/accounts/{account}/ledger",
        json={
            "date": "2026-10-01",
            "amount": "1.01",
            "kind": "withdrawal",
            "payee": "Synthetic",
            "label_id": first,
        },
    )
    assert created.status_code == 201, created.text
    entry = created.json()
    assert entry["label"]["id"] == first
    assert entry["amount"] == "-1.01"
    assert "tags" not in entry and "budget_category_id" not in entry
    assert (await client.delete(f"/api/labels/{first}")).status_code == 409
    changed = await client.patch(
        f"/api/accounts/{account}/ledger/{entry['id']}", json={"label_id": second}
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["label"]["id"] == second
    assert changed.json()["amount"] == entry["amount"]
    assert (await client.delete(f"/api/labels/{first}")).status_code == 204
    cleared = await client.patch(
        f"/api/accounts/{account}/ledger/{entry['id']}", json={"label_id": None}
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["label"] is None
    assert (await client.delete(f"/api/labels/{second}")).status_code == 204
    unknown = await client.patch(
        f"/api/accounts/{account}/ledger/{entry['id']}", json={"label_id": second}
    )
    assert unknown.status_code == 404


async def test_label_search_and_bulk_scope_cover_unloaded_pages(
    client: httpx.AsyncClient,
) -> None:
    account = await _account(client)
    label = await _label(client, "Household")
    async with SessionFactory() as session:
        entries = [
            LedgerEntry(
                account_id=account,
                date=date(2026, 10, 1),
                amount=Decimal("-1.01"),
                payee="Synthetic scope",
                kind=EntryKind.WITHDRAWAL,
                source=EntrySource.MANUAL,
            )
            for _ in range(205)
        ]
        session.add_all(entries)
        await session.flush()
        excluded = entries[-1].id
        await session.commit()
    search = await client.get(
        "/api/ledger/search", params={"q": "Synthetic scope", "limit": 50}
    )
    assert search.status_code == 200, search.text
    assert search.json()["total_matches"] == 205
    assert search.json()["total_sum"] == "-207.05"
    assert len(search.json()["entries"]) == 50
    selection = {
        "select_all": True,
        "q": "Synthetic scope",
        "excluded_entry_ids": [excluded],
    }
    applied = await client.post(
        "/api/ledger/search/bulk-label", json={**selection, "label_id": label}
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["updated_count"] == 204
    uniform = await client.post("/api/ledger/search/label-selection", json=selection)
    assert uniform.json() == {"uniform": True, "label_id": label}
    mixed = await client.post(
        "/api/ledger/search/label-selection",
        json={"select_all": True, "q": "Synthetic scope"},
    )
    assert mixed.json() == {"uniform": False, "label_id": None}
    labelled = await client.get("/api/ledger/search", params={"label": "HOUSEHOLD"})
    assert labelled.json()["total_matches"] == 204
    assert labelled.json()["total_sum"] == "-206.04"
    remainder = await client.get("/api/ledger/search", params={"label": "__no_label__"})
    assert remainder.json()["total_matches"] == 1
    assert remainder.json()["entries"][0]["id"] == excluded
    cleared = await client.post(
        "/api/ledger/search/bulk-label", json={**selection, "label_id": None}
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["updated_count"] == 204
    assert (await client.delete(f"/api/labels/{label}")).status_code == 204


async def test_enter_inherits_or_explicitly_clears_the_series_label(
    client: httpx.AsyncClient,
) -> None:
    account = await _account(client)
    label = await _label(client, "Household")
    payee = (
        await client.post("/api/payees", json={"name": "Synthetic utility"})
    ).json()["id"]
    created = await client.post(
        "/api/recurring",
        json={
            "kind": "bill",
            "payee_id": payee,
            "account_id": account,
            "amount": "25.00",
            "frequency": "monthly",
            "next_date": "2026-10-31",
            "label_id": label,
        },
    )
    assert created.status_code == 201, created.text
    series = created.json()
    assert series["label"]["id"] == label
    for due, override in [("2026-10-31", {}), ("2026-11-30", {"label_id": None})]:
        entered = await client.post(
            f"/api/recurring/{series['id']}/enter",
            json={
                "account_id": account,
                "date": due,
                "amount": "25.00",
                "payee_id": payee,
                **override,
            },
        )
        assert entered.status_code == 200, entered.text
    ledger = await client.get(f"/api/accounts/{account}/ledger")
    entries = ledger.json()["entries"]
    assert [
        (entry["date"], entry["label"]["id"] if entry["label"] else None)
        for entry in entries
    ] == [("2026-10-31", label), ("2026-11-30", None)]
