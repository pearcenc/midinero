"""The demo database: a new migrated file, and the app working on it (#0421).

The file tests generate into a temporary ``*.test.db`` through the same path
``make demo-db`` takes, so a schema change that breaks the generator fails
here. The API tests write the same household into the suite's own disposable
database, because that is the one the app under test is bound to.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from conftest import delete_tables

from app import clock, reporting
from app.config import settings
from app.db import SessionFactory, engine
from app.demo_db import (
    STATEMENTS_DIR,
    DemoExistsError,
    create_demo_database,
    write_household,
)
from app.demo_household import OVERLAP_ACCOUNT, generate, render_qfx
from app.main import app
from app.schema_version import head_revision
from app.sql_query import execute_financial_query

pytestmark = pytest.mark.integration

AS_OF = date(2026, 10, 28)
SEED = 421
DATABASE = "demo.test.db"

_TABLES = (
    "heloc_snapshots",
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


def test_refuses_an_existing_database_without_touching_it(tmp_path: Path) -> None:
    existing = tmp_path / DATABASE
    existing.write_bytes(b"somebody's data")
    with pytest.raises(DemoExistsError):
        create_demo_database(tmp_path, seed=SEED, as_of=AS_OF, database_name=DATABASE)
    assert existing.read_bytes() == b"somebody's data"
    assert not (tmp_path / STATEMENTS_DIR).exists()


def test_refuses_existing_statements(tmp_path: Path) -> None:
    (tmp_path / STATEMENTS_DIR).mkdir()
    with pytest.raises(DemoExistsError):
        create_demo_database(tmp_path, seed=SEED, as_of=AS_OF, database_name=DATABASE)
    assert not (tmp_path / DATABASE).exists()


def test_creates_a_migrated_file_whose_reporting_views_answer(tmp_path: Path) -> None:
    household = create_demo_database(
        tmp_path, seed=SEED, as_of=AS_OF, database_name=DATABASE
    )
    path = tmp_path / DATABASE
    with sqlite3.connect(path) as connection:
        (version,) = connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone()
        (entries,) = connection.execute(
            "SELECT count(*) FROM ledger_entries"
        ).fetchone()
    assert version == head_revision()
    assert entries == len(household.entries)
    statements = sorted(p.name for p in (tmp_path / STATEMENTS_DIR).iterdir())
    assert statements == sorted(s.filename for s in household.statements)

    demo = settings.model_copy(update={"database_url": f"sqlite+aiosqlite:///{path}"})
    for view in reporting.CURATED_VIEWS:
        if view.name == "agent_reporting_forecast":
            continue
        result = json.loads(
            asyncio.run(
                execute_financial_query(demo, f"SELECT count(*) AS n FROM {view.name}")
            )
        )
        assert result["rows"][0][0] >= 0, view.name
    accounts = json.loads(
        asyncio.run(
            execute_financial_query(
                demo, "SELECT count(*) FROM agent_reporting_ledger_entries"
            )
        )
    )
    assert accounts["rows"][0][0] == len(household.entries)


@pytest.fixture
async def demo_household(monkeypatch: pytest.MonkeyPatch):
    async def clear() -> None:
        async with SessionFactory() as session:
            await delete_tables(session, _TABLES)
            await session.commit()
        await engine.dispose()

    monkeypatch.setattr(clock, "today", lambda: AS_OF)
    await clear()
    household = generate(SEED, AS_OF)
    async with SessionFactory() as session:
        await write_household(session, household)
        await session.commit()
    yield household
    await clear()


@pytest.fixture
async def client():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


async def test_every_page_has_something_to_show(demo_household, client) -> None:
    accounts = (await client.get("/api/accounts")).json()
    assert len(accounts) == len(demo_household.accounts)
    for account in accounts:
        ledger = await client.get(f"/api/accounts/{account['id']}/ledger")
        assert ledger.status_code == 200 and ledger.json(), account["name"]

    recurring = (await client.get("/api/recurring")).json()
    past_due = [row for row in recurring if row["overdue_days"] > 0]
    assert 1 <= len(past_due) <= 4
    assert len(recurring) == sum(1 for item in demo_household.recurring if item.active)

    budget = (await client.get("/api/budget")).json()
    assert any(row["planned"] != "0.00" for row in budget["rows"])
    assert any(row["actual"] != "0.00" for row in budget["rows"])

    forecast = await client.get(
        "/api/forecast",
        params={"start": AS_OF.isoformat(), "end": (AS_OF + timedelta(90)).isoformat()},
    )
    assert forecast.status_code == 200
    assert forecast.json()["transactions"]

    # Six months out, joint checking dips toward zero and never below it.
    half_year = await client.get(
        "/api/forecast",
        params={
            "start": AS_OF.isoformat(),
            "end": (AS_OF + timedelta(182)).isoformat(),
        },
    )
    lines = {line["account_name"]: line for line in half_year.json()["accounts"]}
    lowest = min(Decimal(p["balance"]) for p in lines["Joint Checking"]["daily"])
    assert Decimal("0") < lowest < Decimal("1000")
    for line in lines.values():
        if line["kind"] != "credit":
            assert all(Decimal(p["balance"]) > 0 for p in line["daily"])

    # Each card shows two statement payments in the 90-day view.
    payments = Counter(
        t["account_name"]
        for t in forecast.json()["transactions"]
        if t["kind"] == "credit_payment"
    )
    assert payments == {"Household Visa": 2, "Rewards Mastercard": 2}


async def test_importing_the_statements_adds_the_held_back_month(
    demo_household, client
) -> None:
    by_key = {a.key: a for a in demo_household.accounts}
    for statement in demo_household.statements:
        data = render_qfx(statement, by_key[statement.account]).encode("ascii")
        files = {"file": (statement.filename, data)}
        preview = (await client.post("/api/import/parse", files=files)).json()
        assert preview["bound_account_id"] is not None, statement.filename
        summary = (
            await client.post(
                "/api/import",
                data={"account_id": preview["bound_account_id"]},
                files=files,
            )
        ).json()
        assert summary["skipped_count"] == statement.overlap_count
        assert summary["inserted_count"] == (
            len(statement.transactions) - statement.overlap_count
        )
        if statement.account == OVERLAP_ACCOUNT:
            assert summary["skipped_count"] > 0
