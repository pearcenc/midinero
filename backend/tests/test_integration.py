"""API integration checks against a fresh disposable SQLite file.

Migrations run before collection; each case clears its application rows.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from conftest import CODEX_TEST_KEY, configure_codex, delete_tables
from sqlalchemy import func, select, text

import app.sql_query as sql_query
from app import (
    agent_tools,
    cadence,
    clock,
    reporting,
    runtime_settings,
    services,
    settings_file,
)
from app import repositories as repo
from app.api import settings as settings_api
from app.chat_grant import ChatTurnAborted
from app.config import Settings
from app.db import SessionFactory
from app.forecast_service import build_forecast
from app.importmoney import MoneyPosting, MoneySeriesRow
from app.main import app
from app.models import (
    LABEL_PALETTE,
    ChatMessage,
    ChatSession,
    EntryKind,
    LedgerEntry,
)
from app.money import from_minor_units
from app.ofx import parse_ofx
from app.sql_query import (
    FinancialQueryStatus,
    close_financial_query_pool,
    execute_financial_query,
)

pytestmark = pytest.mark.integration

_HAS_DB = bool(os.environ.get("MIDINERO_DATABASE_URL"))
_FIXTURES = Path(__file__).resolve().parent / "fixtures"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _HAS_DB, reason="MIDINERO_DATABASE_URL not set"),
]


@pytest.fixture(autouse=True)
async def _clean_db() -> None:
    if not _HAS_DB:
        yield
        return
    from app.db import engine

    async with SessionFactory() as session:
        await delete_tables(
            session,
            (
                "money_import_record",
                "application_settings",
                "ledger_occurrence_links",
                "ledger_entry_links",
                "recurring_occurrences",
                "recurring_items",
                "payees",
                "labels",
                "ledger_import_overrides",
                "transfers",
                "ledger_entries",
                "imports",
                "import_batches",
                "account_identifiers",
                "accounts",
                "memories",
                "chat_messages",
                "chat_sessions",
            ),
        )
        await session.commit()
    # Drop pooled asyncpg connections before AND after each test so they are
    # never reused across the function-scoped event loops pytest-asyncio spins
    # up per test (avoids "Task was destroyed" from cross-loop pool reuse).
    await engine.dispose()
    yield
    await engine.dispose()


@pytest.fixture
async def client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _fixture_bytes(name: str) -> bytes:
    return (_FIXTURES / name).read_bytes()


async def _create_account(client, name: str, kind: str) -> dict:
    resp = await client.post("/api/accounts", json={"name": name, "kind": kind})
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _commit(client, account_id: int, filename: str) -> dict:
    files = {"file": (filename, _fixture_bytes(filename), "application/qfx")}
    resp = await client.post(
        "/api/import", files=files, data={"account_id": str(account_id)}
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _parse(client, filename: str) -> dict:
    files = {"file": (filename, _fixture_bytes(filename), "application/qfx")}
    resp = await client.post("/api/import/parse", files=files)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _ledger(client, account_id: int, **params) -> dict:
    resp = await client.get(f"/api/accounts/{account_id}/ledger", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_agent_tool_settings_report_the_available_surface(client) -> None:
    """The surface is part of the schema now, so it is available by default.

    It used to be unavailable until somebody set a second DSN (#0218/#0215);
    there is no such setting since #0304 — the agent opens the application's own
    database read-only — so a migrated database has a working SQL tool.
    """
    defaults = await client.get("/api/settings/agent-tools")
    assert defaults.status_code == 200
    assert _sql_fields(defaults.json()) == {
        "query_financial_data_enabled": True,
        "query_financial_data_available": True,
        "query_financial_data_unavailable_reason": None,
    }


def _sql_fields(payload: dict) -> dict:
    return {k: v for k, v in payload.items() if k.startswith("query_financial_data")}


async def test_the_sandbox_backend_is_never_off(
    client, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """pyodide or pyvisor, never off; an unconfigured Pyvisor is refused (#0419)."""
    from app.config import settings as app_settings

    monkeypatch.setattr(app_settings, "sandbox_dir", str(tmp_path / "none"))
    monkeypatch.setattr(app_settings, "pyvisor_base_url", "")
    monkeypatch.setattr(app_settings, "sandbox_channel_fd", -1)
    payload = (await client.get("/api/settings/agent-tools")).json()
    # Local Pyodide is the default and stays effective with no host installed;
    # the missing host is a configuration error on the System tab.
    assert payload["sandbox_backend"] == "pyodide"
    assert payload["sandbox_backend_effective"] == "pyodide"
    by_name = {row["backend"]: row for row in payload["sandbox_backends"]}
    assert set(by_name) == {"pyodide", "pyvisor"}
    assert by_name["pyodide"]["available"] is False
    assert "sandbox-fetch" in by_name["pyodide"]["unavailable_reason"]
    system = (await client.get("/api/settings/system")).json()
    facts = {fact["name"]: fact for fact in system["derived"]}
    assert facts["compute_sandbox"]["value"] == "Local Python (Pyodide): not installed"
    assert "make sandbox-fetch" in facts["compute_sandbox"]["detail"]
    for refused_choice, code in (("off", 422), ("both", 422), ("pyvisor", 409)):
        refused = await client.patch(
            "/api/settings/agent-tools", json={"sandbox_backend": refused_choice}
        )
        assert refused.status_code == code, refused.text
    assert (
        await client.patch(
            "/api/settings/agent-tools", json={"sandbox_backend": "pyodide"}
        )
    ).status_code == 200

    monkeypatch.setattr(app_settings, "pyvisor_base_url", "https://pyvisor.test")
    chosen = await client.patch(
        "/api/settings/agent-tools", json={"sandbox_backend": "pyvisor"}
    )
    assert chosen.status_code == 200, chosen.text
    assert chosen.json()["sandbox_backend_effective"] == "pyvisor"
    # A stored Pyvisor whose server goes away runs as Pyodide; not an error.
    monkeypatch.setattr(app_settings, "pyvisor_base_url", "")
    later = (await client.get("/api/settings/agent-tools")).json()
    assert later["sandbox_backend"] == "pyvisor"
    assert later["sandbox_backend_effective"] == "pyodide"
    system = (await client.get("/api/settings/system")).json()
    facts = {fact["name"]: fact for fact in system["derived"]}
    assert facts["compute_sandbox"]["detail"].startswith(
        "Pyvisor server is selected but unavailable:"
    )
    await client.patch("/api/settings/agent-tools", json={"sandbox_backend": "pyodide"})


async def test_agent_tool_settings_fail_closed_when_the_surface_is_missing(
    client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Enabling the tool against a database without the views is refused."""
    monkeypatch.setattr(
        settings_api,
        "financial_query_status",
        AsyncMock(
            return_value=FinancialQueryStatus(
                available=False, reason="apply the migrations"
            )
        ),
    )
    unavailable = await client.patch(
        "/api/settings/agent-tools",
        json={"query_financial_data_enabled": True},
    )
    assert unavailable.status_code == 409


async def test_agent_tool_settings_enable_sql_when_reporting_probe_succeeds(
    client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        settings_api,
        "financial_query_status",
        AsyncMock(return_value=FinancialQueryStatus(available=True, reason=None)),
    )
    enabled = await client.patch(
        "/api/settings/agent-tools",
        json={"query_financial_data_enabled": True},
    )
    assert enabled.status_code == 200
    assert _sql_fields(enabled.json()) == {
        "query_financial_data_enabled": True,
        "query_financial_data_available": True,
        "query_financial_data_unavailable_reason": None,
    }
    assert (await client.get("/api/settings/agent-tools")).json() == enabled.json()


async def test_financial_query_executes_against_reporting_views_with_exact_money(
    client,
) -> None:
    acct = await _create_account(client, "SQL checking", "checking")
    label = await client.post("/api/labels", json={"name": "Dining Out"})
    assert label.status_code == 201
    for index, amount in enumerate(("12.30", "-2.10")):
        response = await client.post(
            f"/api/accounts/{acct['id']}/ledger",
            json={
                "date": "2026-08-26",
                "amount": amount,
                "payee": "SQL test",
            },
        )
        assert response.status_code == 201
        if index == 0:
            async with SessionFactory() as session:
                await repo.set_entry_label(
                    session, response.json()["id"], label.json()["id"]
                )
                await session.commit()

    configured = Settings(
        _env_file=None, database_url=os.environ["MIDINERO_DATABASE_URL"]
    )
    payload = json.loads(
        await execute_financial_query(
            configured,
            "WITH scoped AS (SELECT * FROM agent_reporting_ledger_entries), "
            "totals AS (SELECT account_name, count(*) AS entries, sum(amount_cents) AS total_cents FROM scoped GROUP BY account_name) "
            "SELECT totals.account_name, entries, money(total_cents) AS total, "
            "(SELECT group_concat(DISTINCT label_name) FROM scoped WHERE scoped.account_name = totals.account_name) AS labels FROM totals",
        )
    )
    assert payload["complete"] is True
    assert payload["row_count"] == 1
    assert payload["rows"] == [["SQL checking", 2, "10.20", "Dining Out"]]
    await close_financial_query_pool()


async def test_financial_query_executes_the_supported_expression_contract(
    client,
) -> None:
    acct = await _create_account(client, "SQL expressions", "checking")
    tag = await client.post("/api/labels", json={"name": "Dining Out"})
    entry = await client.post(
        f"/api/accounts/{acct['id']}/ledger",
        json={
            "date": "2026-08-26",
            "amount": "-12.30",
            "payee": "SQL expression test",
            "tag_ids": [tag.json()["id"]],
        },
    )
    assert entry.status_code == 201
    async with SessionFactory() as session:
        target = await session.get(LedgerEntry, entry.json()["id"])
        assert target is not None
        target.label_id = tag.json()["id"]
        await session.commit()

    configured = Settings(
        _env_file=None, database_url=os.environ["MIDINERO_DATABASE_URL"]
    )
    payload = json.loads(
        await execute_financial_query(
            configured,
            "SELECT strftime('%Y-%m-%d', e.date) AS day, e.account_name "
            "FROM agent_reporting_ledger_entries e "
            "WHERE e.amount_cents < 0 AND "
            "(e.payee IS NOT NULL OR e.memo IS NOT NULL) AND "
            "NOT (e.amount_cents = 0) AND e.label_name = 'Dining Out'",
        )
    )
    assert payload["rows"] == [["2026-08-26", "SQL expressions"]]


async def test_the_agent_reads_the_apps_own_database_and_nothing_else() -> None:
    """What replaced bug #0218's established-by-connecting guard (#0304).

    #0218 made "is the agent reading the database the app is serving?" a fact
    established by connecting rather than inferred from two configuration
    strings. With one file the property holds by construction: the agent opens
    the application's own URL read-only, so there is no second connection to
    resolve and nothing to point at another database. What is asserted here is
    the property itself, on live data — the agent's answer and the app's own
    reader agree, because they are reading the same file.
    """
    async with SessionFactory() as session:
        account = await repo.create_account(
            session, name="Shared", kind="checking", institution_name=None
        )
        await repo.create_ledger_entry(
            session,
            account_id=account.id,
            entry_date=date(2026, 8, 1),
            amount=Decimal("-42.50"),
            payee="Only Visible In One Place",
            memo=None,
            check_num=None,
            kind=EntryKind.WITHDRAWAL,
        )
        await session.commit()

    settings = Settings(
        _env_file=None, database_url=os.environ["MIDINERO_DATABASE_URL"]
    )
    payload = json.loads(
        await execute_financial_query(
            settings,
            "SELECT money(sum(amount_cents)) AS total "
            "FROM agent_reporting_ledger_entries WHERE payee = "
            "'Only Visible In One Place'",
        )
    )
    assert payload["rows"] == [["-42.50"]]

    # And the connection it opened is the application's file, not a second one
    # somebody could configure.
    assert sql_query.database_path(settings) is not None
    assert not hasattr(settings, "agent_database_url")


async def test_agent_reporting_payees_names_the_catalog_and_its_use() -> None:
    """The payee catalog is readable, counts only what links to it, and shows a
    brand-new payee — the id ``create_recurring`` requires (#0249)."""
    async with SessionFactory() as session:
        acct = await repo.create_account(
            session, name="Checking", kind="checking", institution_name=None
        )
        await session.commit()
        account = acct.id
        used = await repo.create_payee(session, "Lemonade Insurance")
        await repo.create_payee(session, "Never Billed")
        await session.commit()
        used_id = used.id
        await services.create_recurring(
            session,
            kind="bill",
            payee_id=used_id,
            account_id=account,
            amount="18.42",
            frequency="monthly",
            next_date=date(2026, 10, 1),
            remaining_count=None,
            memo=None,
        )
        await session.commit()
        # A ledger row's payee is free text and never links to the catalog, so
        # it must not move any count in this view.
        await session.execute(
            text(
                "INSERT INTO ledger_entries (account_id, date, amount, payee, kind, "
                "source) VALUES (:a, '2026-09-01', -1842, 'LEMONADE INSURANCE', "
                "'manual', 'manual')"
            ),
            {"a": account},
        )
        await session.commit()

        rows = (
            await session.execute(
                text(
                    "SELECT payee_id, payee, recurring_item_count "
                    "FROM agent_reporting_payees ORDER BY payee"
                )
            )
        ).all()

    assert [(r.payee, r.recurring_item_count) for r in rows] == [
        ("Lemonade Insurance", 1),
        ("Never Billed", 0),
    ]
    assert {r.payee: r.payee_id for r in rows}["Lemonade Insurance"] == used_id


async def test_the_reporting_contract_and_the_prompt_are_one_list() -> None:
    """The model-facing contract is stated once and holds (#0304).

    The model reads the tool docstring, so it needs the actual view columns. Rather than restate the columns a third
    time, this reads them out of the database and asserts the docstring carries
    exactly that signature — so the schema, the authorizer's allowlist and the
    prompt are one list.
    """
    documented = " ".join((agent_tools.query_financial_data.__doc__ or "").split())
    async with SessionFactory() as session:
        for relation in reporting.CURATED_VIEWS:
            result = await session.execute(
                text(f"SELECT * FROM {relation.name} LIMIT 0")
            )
            columns = list(result.keys())
            signature = f"{relation.name}({', '.join(columns)})"
            assert signature in documented, signature

    # The forecast relation is materialized rather than defined in SQL, so its
    # columns come from the module that builds it.
    forecast_signature = "{}({})".format(
        reporting.FORECAST_RELATION,
        ", ".join(name for name, _ in reporting.FORECAST_COLUMNS),
    )
    assert forecast_signature in documented

    # And no relation exposes an identifier the surface never carried.
    async with SessionFactory() as session:
        exposed: set[str] = set()
        for relation in reporting.CURATED_VIEWS:
            result = await session.execute(
                text(f"SELECT * FROM {relation.name} LIMIT 0")
            )
            exposed.update(result.keys())
    assert not exposed & {"account_number", "routing_number", "check_num", "fitid"}


async def test_reporting_views_reconcile_live_domain_facts_and_relationships() -> None:
    today = clock.today()
    async with SessionFactory() as session:
        checking = await repo.create_account(
            session,
            name="Reporting checking",
            kind="checking",
            institution_name="Reporting bank",
            opening_balance=Decimal("100.00"),
        )
        savings = await repo.create_account(
            session,
            name="Reporting savings",
            kind="savings",
            institution_name=None,
            opening_balance=Decimal("20.00"),
        )
        alpha = await repo.create_label(session, "Alpha")
        zulu = await repo.create_label(session, "Zulu")
        labelled = await repo.create_ledger_entry(
            session,
            account_id=checking.id,
            entry_date=today,
            amount=Decimal("-12.34"),
            payee="Labelled reporting row",
            memo="memo",
            check_num=None,
        )
        unlabelled = await repo.create_ledger_entry(
            session,
            account_id=checking.id,
            entry_date=today,
            amount=Decimal("2.00"),
            payee="Unlabelled reporting row",
            memo=None,
            check_num=None,
        )
        await repo.set_entry_label(session, labelled.id, zulu.id)
        from_leg = await repo.create_ledger_entry(
            session,
            account_id=checking.id,
            entry_date=today,
            amount=Decimal("-5.00"),
            payee="Reporting transfer",
            memo=None,
            check_num=None,
            kind=EntryKind.TRANSFER,
        )
        to_leg = await repo.create_ledger_entry(
            session,
            account_id=savings.id,
            entry_date=today,
            amount=Decimal("5.00"),
            payee="Reporting transfer",
            memo=None,
            check_num=None,
            kind=EntryKind.TRANSFER,
        )
        transfer = await repo.create_transfer(
            session, from_entry_id=from_leg.id, to_entry_id=to_leg.id
        )
        payee = await repo.create_payee(session, "Reporting recurring payee")
        recurring = await services.create_recurring(
            session,
            kind="bill",
            payee_id=payee.id,
            account_id=checking.id,
            amount="7.89",
            frequency="biweekly",
            next_date=today - timedelta(days=2),
            remaining_count=3,
            memo="recurring memo",
            label_id=alpha.id,
        )
        await session.commit()

        expected_balances = {
            checking.id: await repo.account_balance(session, checking.id),
            savings.id: await repo.account_balance(session, savings.id),
        }
        occurrence = await repo.get_pending_occurrence(session, recurring.id)
        expected_recurring = services.compose_series(
            recurring,
            payee.name,
            checking.name,
            occurrence,
            today,
            alpha,
            last_posted=await repo.get_last_posted(session, recurring.id),
        )
        account_rows = (
            (
                await session.execute(
                    text(
                        "SELECT account_id, money(current_balance_cents) AS current_balance "
                        "FROM agent_reporting_accounts"
                    )
                )
            )
            .mappings()
            .all()
        )
        ledger_rows = (
            (
                await session.execute(
                    text(
                        "SELECT ledger_entry_id, transfer_id, transfer_direction, "
                        "label_id, label_name FROM agent_reporting_ledger_entries"
                    )
                )
            )
            .mappings()
            .all()
        )
        recurring_row = (
            (
                await session.execute(
                    text(
                        "SELECT *, money(signed_amount_cents) AS signed_amount, money(scheduled_amount_cents) AS scheduled_amount FROM agent_reporting_recurring_items "
                        "WHERE recurring_item_id = :item"
                    ),
                    {"item": recurring.id},
                )
            )
            .mappings()
            .one()
        )
        label_usage = (
            await session.execute(
                text(
                    "SELECT label_name, ledger_entry_count, recurring_item_count "
                    "FROM agent_reporting_labels ORDER BY label_name"
                )
            )
        ).all()
        empty_count = (
            await session.execute(
                text(
                    "SELECT count(*) FROM agent_reporting_ledger_entries "
                    "WHERE date < '1900-01-01'"
                )
            )
        ).scalar_one()

    assert {
        row["account_id"]: Decimal(row["current_balance"]) for row in account_rows
    } == (expected_balances)
    ledger_by_id = {row["ledger_entry_id"]: row for row in ledger_rows}
    labelled_row = ledger_by_id[labelled.id]
    assert (labelled_row["label_id"], labelled_row["label_name"]) == (zulu.id, "Zulu")
    unlabelled_row = ledger_by_id[unlabelled.id]
    assert (unlabelled_row["label_id"], unlabelled_row["label_name"]) == (None, None)
    assert (
        ledger_by_id[from_leg.id]["transfer_id"],
        ledger_by_id[from_leg.id]["transfer_direction"],
    ) == (
        transfer.id,
        "from",
    )
    assert (
        ledger_by_id[to_leg.id]["transfer_id"],
        ledger_by_id[to_leg.id]["transfer_direction"],
    ) == (
        transfer.id,
        "to",
    )
    assert recurring_row["payee_id"] == expected_recurring.payee_id
    assert recurring_row["frequency_label"] == expected_recurring.frequency_label
    assert recurring_row["occurrence_status"] == expected_recurring.occurrence_status
    assert Decimal(recurring_row["signed_amount"]) == -Decimal(
        expected_recurring.amount
    )
    assert Decimal(recurring_row["scheduled_amount"]) == Decimal(
        expected_recurring.scheduled_amount or "0"
    )
    assert recurring_row["overdue_days"] == expected_recurring.overdue_days
    assert recurring_row["liveness"] == expected_recurring.liveness
    assert expected_recurring.label is not None
    assert recurring_row["label_id"] == expected_recurring.label.id == alpha.id
    assert recurring_row["label_name"] == "Alpha"
    assert label_usage == [("Alpha", 0, 1), ("Zulu", 1, 0)]
    assert empty_count == 0

    # Ordinary views are live: a separately committed change is visible on the
    # next statement without any materialized-view refresh window.
    async with SessionFactory() as writer:
        await repo.create_ledger_entry(
            writer,
            account_id=checking.id,
            entry_date=today,
            amount=Decimal("3.21"),
            payee="Concurrent reporting row",
            memo=None,
            check_num=None,
        )
        await writer.commit()
    async with SessionFactory() as reader:
        refreshed = (
            await reader.execute(
                text(
                    "SELECT money(current_balance_cents) FROM agent_reporting_accounts "
                    "WHERE account_id = :account"
                ),
                {"account": checking.id},
            )
        ).scalar_one()
    assert Decimal(refreshed) == expected_balances[checking.id] + Decimal("3.21")


async def test_reporting_date_basis_is_the_app_zone_not_the_session() -> None:
    """Bug #0190: the reporting layer answers on the app's date, not UTC.

    `date('now')` is UTC, so a view built on it reports one more overdue day
    than the UI for the hours between the local midnight and UTC's. The basis is
    `local_today()`, which on PostgreSQL was a `SECURITY DEFINER` function
    reading the stored `local_timezone` and is now a per-connection Python
    function over :mod:`app.clock` (#0304) — the same single source, with no DDL
    behind a settings save either way.
    """
    async with SessionFactory() as session:
        row = (
            await session.execute(
                text("SELECT local_today() AS local_today, date('now') AS utc_today")
            )
        ).one()
        # Every date-bearing curated view derives today from the same function
        # rather than from the reader's own clock.
        view_definition = (
            await session.execute(
                text(
                    "SELECT sql FROM sqlite_master WHERE type = 'view' "
                    "AND name = 'agent_reporting_recurring_items'"
                )
            )
        ).scalar_one()

    assert row.local_today == clock.today().isoformat()
    # UTC's date is deliberately not the basis: a reader gets the app's date.
    assert row.utc_today in {
        row.local_today,
        (clock.today() + timedelta(days=1)).isoformat(),
    }
    assert "local_today()" in view_definition
    assert "date('now')" not in view_definition
    assert "CURRENT_DATE" not in view_definition.upper()


async def test_reporting_overdue_days_track_the_local_date() -> None:
    """A bill due today is never overdue, whatever the database session's zone."""
    today = clock.today()
    async with SessionFactory() as session:
        account = await repo.create_account(
            session,
            name="Overdue basis checking",
            kind="checking",
            institution_name=None,
            opening_balance=Decimal("500.00"),
        )
        payee = await repo.create_payee(session, "Overdue basis payee")
        due_today = await services.create_recurring(
            session,
            kind="bill",
            payee_id=payee.id,
            account_id=account.id,
            amount="10.00",
            frequency="monthly",
            next_date=today,
            remaining_count=None,
            memo=None,
        )
        due_yesterday = await services.create_recurring(
            session,
            kind="bill",
            payee_id=payee.id,
            account_id=account.id,
            amount="11.00",
            frequency="monthly",
            next_date=today - timedelta(days=1),
            remaining_count=None,
            memo=None,
        )
        await session.commit()
        rows = (
            (
                await session.execute(
                    text(
                        "SELECT recurring_item_id, overdue_days, liveness "
                        "FROM agent_reporting_recurring_items "
                        "WHERE recurring_item_id IN (:first, :second)"
                    ),
                    {"first": due_today.id, "second": due_yesterday.id},
                )
            )
            .mappings()
            .all()
        )
    by_id = {row["recurring_item_id"]: row for row in rows}
    assert by_id[due_today.id]["overdue_days"] == 0
    assert by_id[due_today.id]["liveness"] == "active"
    assert by_id[due_yesterday.id]["overdue_days"] == 1


#: The reporting forecast is a relation the agent's connection materializes per
#: query from `build_forecast` — the same function `read_forecast` calls (#0304)
#: — so it is queried the way the model queries it rather than through the app's
#: own session. Reconciling the two is therefore reconciling one implementation
#: with itself, which is the point: the SQL twin migration 0023 and bug #0163
#: came out of no longer exists.
async def _agent_forecast(start: date, end: date, account_id: int) -> list[dict]:
    settings = Settings(
        _env_file=None, database_url=os.environ["MIDINERO_DATABASE_URL"]
    )
    payload = json.loads(
        await execute_financial_query(
            settings,
            "SELECT * FROM agent_reporting_forecast "
            f"WHERE account_id = {account_id} "
            f"AND projection_date >= '{start.isoformat()}' "
            f"AND projection_date <= '{end.isoformat()}' LIMIT 1000",
        )
    )
    names = [column["name"] for column in payload["columns"]]
    return [dict(zip(names, row, strict=True)) for row in payload["rows"]]


async def test_reporting_forecast_reconciles_with_authoritative_service() -> None:
    today = clock.today()
    start, end = today, today + timedelta(days=5)
    async with SessionFactory() as session:
        account = await repo.create_account(
            session,
            name="Forecast SQL parity",
            kind="checking",
            institution_name=None,
            opening_balance=Decimal("100.00"),
        )
        payee = await repo.create_payee(session, "Forecast SQL payee")
        await services.create_recurring(
            session,
            kind="bill",
            payee_id=payee.id,
            account_id=account.id,
            amount="12.34",
            frequency="monthly",
            next_date=today - timedelta(days=65),
            remaining_count=None,
            memo=None,
        )
        await repo.create_ledger_entry(
            session,
            account_id=account.id,
            entry_date=today + timedelta(days=2),
            amount=Decimal("-5.00"),
            payee="Future register row",
            memo=None,
            check_num=None,
        )
        await session.commit()
        expected = await build_forecast(session, start, end, [account.id])
    rows = await _agent_forecast(start, end, account.id)
    overdue = [t for t in expected.transactions if t.due_date < today]
    assert len(overdue) >= 2
    assert all(t.projection_date == today for t in overdue)
    assert Decimal(expected.accounts[0].daily[0].balance) == (
        Decimal("100")
        + sum(
            Decimal(t.amount)
            for t in expected.transactions
            if t.projection_date == today
        )
    )

    transaction_rows = [row for row in rows if row["record_type"] == "transaction"]
    assert [
        (
            row["item_id"],
            row["kind"],
            row["due_date"],
            row["projection_date"],
            from_minor_units(row["amount_cents"], 2),
            row["payee"],
        )
        for row in transaction_rows
    ] == [
        (
            txn.item_id,
            txn.kind,
            txn.due_date.isoformat(),
            txn.projection_date.isoformat(),
            Decimal(txn.amount),
            txn.payee,
        )
        for txn in expected.transactions
    ]
    daily_rows = [row for row in rows if row["record_type"] == "daily_balance"]
    assert [
        (row["due_date"], from_minor_units(row["balance_cents"], 2))
        for row in daily_rows
    ] == [
        (point.date.isoformat(), Decimal(point.balance))
        for point in expected.accounts[0].daily
    ]
    timestamps = {row["data_as_of"] for row in rows}
    assert len(timestamps) == 1


async def test_reporting_forecast_reconciles_credit_card_payoffs() -> None:
    today = clock.today()
    start, end = today, today + timedelta(days=65)
    async with SessionFactory() as session:
        account = await repo.create_account(
            session,
            name="Forecast SQL credit",
            kind="credit",
            institution_name=None,
            opening_balance=Decimal("-80.00"),
            statement_close_day=15,
            payment_due_day=28,
        )
        account.statement_balance = Decimal("-100.00")
        account.statement_balance_asof = today
        await repo.create_ledger_entry(
            session,
            account_id=account.id,
            entry_date=today,
            amount=Decimal("20.00"),
            payee="Recent card payment",
            memo=None,
            check_num=None,
        )
        await session.commit()
        expected = await build_forecast(session, start, end, [account.id])
    rows = await _agent_forecast(start, end, account.id)

    transaction_rows = [row for row in rows if row["record_type"] == "transaction"]
    assert [
        (row["item_id"], row["due_date"], from_minor_units(row["amount_cents"], 2))
        for row in transaction_rows
    ] == [
        (txn.item_id, txn.due_date.isoformat(), Decimal(txn.amount))
        for txn in expected.transactions
    ]
    daily_rows = [row for row in rows if row["record_type"] == "daily_balance"]
    assert [
        (row["due_date"], from_minor_units(row["balance_cents"], 2))
        for row in daily_rows
    ] == [
        (point.date.isoformat(), Decimal(point.balance))
        for point in expected.accounts[0].daily
    ]


async def test_reporting_forecast_reconciles_scheduled_card_payment() -> None:
    """Issue #0163 parity: a future-dated credit on the card nets out of the
    projected payoff in the SQL twin exactly as it does in ``app/forecast.py``."""
    today = clock.today()
    start, end = today, today + timedelta(days=65)
    async with SessionFactory() as session:
        account = await repo.create_account(
            session,
            name="Forecast SQL scheduled payment",
            kind="credit",
            institution_name=None,
            opening_balance=Decimal("-80.00"),
            statement_close_day=15,
            payment_due_day=28,
        )
        account.statement_balance = Decimal("-100.00")
        account.statement_balance_asof = today
        for entry_date, amount, payee in (
            (today, Decimal("20.00"), "Posted card payment"),
            (today + timedelta(days=3), Decimal("60.00"), "Scheduled card payment"),
        ):
            await repo.create_ledger_entry(
                session,
                account_id=account.id,
                entry_date=entry_date,
                amount=amount,
                payee=payee,
                memo=None,
                check_num=None,
            )
        await session.commit()
        expected = await build_forecast(session, start, end, [account.id])
    rows = await _agent_forecast(start, end, account.id)

    # 100 owed less the 60 already scheduled leaves 40 to project.
    assert sum(Decimal(t.amount) for t in expected.transactions) == Decimal("-40.00")
    transaction_rows = [row for row in rows if row["record_type"] == "transaction"]
    assert [
        (row["item_id"], row["due_date"], from_minor_units(row["amount_cents"], 2))
        for row in transaction_rows
    ] == [
        (txn.item_id, txn.due_date.isoformat(), Decimal(txn.amount))
        for txn in expected.transactions
    ]
    daily_rows = [row for row in rows if row["record_type"] == "daily_balance"]
    assert [
        (row["due_date"], from_minor_units(row["balance_cents"], 2))
        for row in daily_rows
    ] == [
        (point.date.isoformat(), Decimal(point.balance))
        for point in expected.accounts[0].daily
    ]


async def test_reporting_forecast_omits_a_fully_scheduled_card_payoff() -> None:
    """A card the user has already scheduled in full projects nothing at all —
    no payoff rows, and no phantom $0.00 halves — in both implementations."""
    today = clock.today()
    start, end = today, today + timedelta(days=65)
    async with SessionFactory() as session:
        account = await repo.create_account(
            session,
            name="Forecast SQL fully scheduled",
            kind="credit",
            institution_name=None,
            opening_balance=Decimal("-100.00"),
            statement_close_day=15,
            payment_due_day=28,
        )
        account.statement_balance = Decimal("-100.00")
        account.statement_balance_asof = today
        await repo.create_ledger_entry(
            session,
            account_id=account.id,
            entry_date=today + timedelta(days=3),
            amount=Decimal("100.00"),
            payee="Scheduled card payoff",
            memo=None,
            check_num=None,
        )
        await session.commit()
        expected = await build_forecast(session, start, end, [account.id])
    rows = [
        row
        for row in await _agent_forecast(start, end, account.id)
        if row["record_type"] == "transaction"
    ]

    assert expected.transactions == []
    assert rows == []


async def test_reporting_forecast_reconciles_every_recurring_cadence() -> None:
    today = clock.today()
    start, end = today, today + timedelta(days=400)
    async with SessionFactory() as session:
        account = await repo.create_account(
            session,
            name="Forecast SQL cadence parity",
            kind="checking",
            institution_name=None,
            opening_balance=Decimal("0.00"),
        )
        for index, frequency in enumerate(cadence.FREQUENCIES):
            payee = await repo.create_payee(session, f"Cadence {frequency}")
            await services.create_recurring(
                session,
                kind="deposit",
                payee_id=payee.id,
                account_id=account.id,
                amount=str(Decimal(index + 1) / 100),
                frequency=frequency,
                next_date=today + timedelta(days=1),
                remaining_count=None,
                memo=None,
            )

        expected = await build_forecast(session, start, end, [account.id])
    rows = [
        row
        for row in await _agent_forecast(start, end, account.id)
        if row["record_type"] == "transaction"
    ]

    actual_transactions = [
        (
            row["item_id"],
            row["kind"],
            row["due_date"],
            from_minor_units(row["amount_cents"], 2),
            row["payee"],
        )
        for row in rows
    ]
    expected_transactions = [
        (
            txn.item_id,
            txn.kind,
            txn.due_date.isoformat(),
            Decimal(txn.amount),
            txn.payee,
        )
        for txn in expected.transactions
    ]
    assert Counter(actual_transactions) == Counter(expected_transactions)


# ---- AC.1 -------------------------------------------------------------------


async def test_account_crud(client) -> None:
    checking = await _create_account(client, "Checking", "checking")
    await _create_account(client, "Savings", "savings")
    await _create_account(client, "Card", "credit")

    resp = await client.get("/api/accounts")
    assert resp.status_code == 200
    kinds = {a["kind"] for a in resp.json()}
    assert kinds == {"checking", "savings", "credit"}

    # Read single.
    got = await client.get(f"/api/accounts/{checking['id']}")
    assert got.status_code == 200
    assert got.json()["name"] == "Checking"
    assert got.json()["kind"] == "checking"

    # Missing -> 404.
    missing = await client.get("/api/accounts/999999")
    assert missing.status_code == 404


async def test_delete_account(client) -> None:
    acct = await _create_account(client, "Doomed", "checking")
    resp = await client.delete(f"/api/accounts/{acct['id']}")
    assert resp.status_code == 204
    gone = await client.get(f"/api/accounts/{acct['id']}")
    assert gone.status_code == 404


async def test_delete_account_with_data_cascades(client) -> None:
    """An account with ledger rows, imports, and a binding can be deleted.

    Regression for a foreign-key crash (HTTP 500) when an account owned any
    data: the identifier/import/ledger rows now cascade on account deletion.
    """
    acct = await _create_account(client, "Doomed Data", "checking")
    await _commit(client, acct["id"], "bank_verbose.qfx")

    # Confirm the account is gone once deletion cascades its data.
    resp = await client.delete(f"/api/accounts/{acct['id']}")
    assert resp.status_code == 204
    gone = await client.get(f"/api/accounts/{acct['id']}")
    assert gone.status_code == 404

    # The identifier binding was cascaded away: the same source can now be
    # imported into a fresh account (would otherwise be "already bound").
    fresh = await _create_account(client, "Fresh", "checking")
    summary = await _commit(client, fresh["id"], "bank_verbose.qfx")
    assert summary["inserted_count"] == 2
    assert summary["skipped_count"] == 0


# ---- AC.2 -------------------------------------------------------------------


async def test_import_single_and_dedup(client) -> None:
    acct = await _create_account(client, "Bank", "checking")

    summary = await _commit(client, acct["id"], "bank_verbose.qfx")
    assert summary["inserted_count"] == 2
    assert summary["skipped_count"] == 0

    page = await _ledger(client, acct["id"])
    assert len(page["entries"]) == 2
    amounts = {e["amount"] for e in page["entries"]}
    assert amounts == {"2043.52", "-30.00"}
    # First import anchors the opening balance from the statement ledger
    # balance (8276.74 - 2013.52 = 6263.22), so running/current balances are
    # correct even though only a 2-row window is stored.
    assert {e["running_balance"] for e in page["entries"]} == {
        "6233.22",
        "8276.74",
    }

    got = await client.get(f"/api/accounts/{acct['id']}")
    assert got.json()["opening_balance"] == "6263.22"
    assert got.json()["current_balance"] == "8276.74"

    # Dedup: re-import inserts zero new rows and does NOT re-infer.
    summary2 = await _commit(client, acct["id"], "bank_verbose.qfx")
    assert summary2["inserted_count"] == 0
    assert summary2["skipped_count"] == 2
    page2 = await _ledger(client, acct["id"])
    assert len(page2["entries"]) == 2
    assert (await client.get(f"/api/accounts/{acct['id']}")).json()[
        "opening_balance"
    ] == "6263.22"


@pytest.mark.parametrize(
    ("support", "winner"),
    [((2, 0), 0), ((3, 2), 0), ((2, 3), 1), ((2, 2), None), ((1, 0), None)],
)
async def test_import_infers_only_unique_consensus_and_preserves_reimport_edits(
    client, support: tuple[int, int], winner: int | None
) -> None:
    from sqlalchemy import select

    from app.db import SessionFactory
    from app.models import LedgerEntry

    acct = await _create_account(client, "Consensus Bank", "checking")
    tags = [
        (await client.post("/api/labels", json={"name": name})).json()
        for name in ("Household", "Travel", "Explicit")
    ]
    for tag_index, count in enumerate(support):
        for index in range(count):
            entry = await client.post(
                f"/api/accounts/{acct['id']}/ledger",
                json={
                    "date": "2026-01-01",
                    "amount": "-30.00",
                    "payee": f"Withdrawal Venmo {index}",
                },
            )
            assert entry.status_code == 201, entry.text
            async with SessionFactory() as session:
                target = await session.get(LedgerEntry, entry.json()["id"])
                assert target is not None
                target.label_id = tags[tag_index]["id"]
                await session.commit()

    summary = await _commit(client, acct["id"], "bank_verbose.qfx")
    assert summary["inserted_count"] == 2

    async with SessionFactory() as session:
        imported_id = await session.scalar(
            select(LedgerEntry.id).where(
                LedgerEntry.account_id == acct["id"],
                LedgerEntry.fitid == "verbose-fixture-01",
            )
        )
        inferred = list(
            await session.scalars(
                select(LedgerEntry.label_id).where(LedgerEntry.id == imported_id)
            )
        )
    assert inferred == ([None] if winner is None else [tags[winner]["id"]])

    async with SessionFactory() as session:
        from app import repositories as repo

        assert imported_id is not None
        await repo.set_entry_label(session, imported_id, tags[2]["id"])
        await session.commit()
    repeated = await _commit(client, acct["id"], "bank_verbose.qfx")
    assert repeated["inserted_count"] == 0
    assert repeated["skipped_count"] == 2
    async with SessionFactory() as session:
        preserved = list(
            await session.scalars(
                select(LedgerEntry.label_id).where(LedgerEntry.id == imported_id)
            )
        )
    assert preserved == [tags[2]["id"]]


# ---- AC.3 -------------------------------------------------------------------


async def test_first_import_binds_and_routes(client) -> None:
    acct = await _create_account(client, "First", "checking")

    # First parse of a fresh identifier set: no binding.
    preview = await _parse(client, "bank_verbose.qfx")
    assert preview["bound_account_id"] is None
    assert preview["identifiers"]["account_number"] == "9000000201"
    assert preview["kind"] == "bank"

    # Commit binds the identifiers to this account.
    await _commit(client, acct["id"], "bank_verbose.qfx")
    ids = await client.get(f"/api/accounts/{acct['id']}/identifiers")
    assert ids.status_code == 200
    assert len(ids.json()) == 1
    assert ids.json()[0]["account_number"] == "9000000201"

    # A later parse of the same identifier set auto-reports the binding.
    preview2 = await _parse(client, "bank_verbose.qfx")
    assert preview2["bound_account_id"] == acct["id"]


async def test_manual_identifier_link(client) -> None:
    acct = await _create_account(client, "Manual", "savings")
    payload = {
        "kind": "bank",
        "routing_number": "123456789",
        "account_number": "A111",
        "institution_id": "FID-1",
    }
    resp = await client.post(f"/api/accounts/{acct['id']}/identifiers", json=payload)
    assert resp.status_code == 201, resp.text
    linked = resp.json()
    assert linked["routing_number"] == "123456789"

    listed = await client.get(f"/api/accounts/{acct['id']}/identifiers")
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    # Duplicate natural key -> 409.
    dup = await client.post(f"/api/accounts/{acct['id']}/identifiers", json=payload)
    assert dup.status_code == 409


# ---- AC.5 -------------------------------------------------------------------


async def test_ledger_running_balance(client) -> None:
    acct = await _create_account(client, "Running", "checking")
    rows = [
        {"date": "2026-01-01", "amount": "100.00", "payee": "A"},
        {"date": "2026-01-02", "amount": "-30.00", "payee": "B"},
        {"date": "2026-01-03", "amount": "5.50", "payee": "C"},
    ]
    for row in rows:
        r = await client.post(f"/api/accounts/{acct['id']}/ledger", json=row)
        assert r.status_code == 201, r.text

    page = await _ledger(client, acct["id"])
    assert [e["running_balance"] for e in page["entries"]] == [
        "100.00",
        "70.00",
        "75.50",
    ]
    assert page["balance_before"] == "0.00"
    # Tail window holds the whole ledger: nothing older or newer to page to.
    assert page["prev_cursor"] is None
    assert page["next_cursor"] is None


async def test_single_row_running_balance_backdated(client) -> None:
    acct = await _create_account(client, "Backdated", "checking")

    r2 = await client.post(
        f"/api/accounts/{acct['id']}/ledger",
        json={"date": "2026-01-02", "amount": "100.00", "payee": "B"},
    )
    assert r2.status_code == 201
    await client.post(
        f"/api/accounts/{acct['id']}/ledger",
        json={"date": "2026-01-03", "amount": "50.00", "payee": "C"},
    )

    # A backdated 01-01 row has nothing before it, so its single-row running
    # balance is its own amount (AC.5), not the account total.
    r3 = await client.post(
        f"/api/accounts/{acct['id']}/ledger",
        json={"date": "2026-01-01", "amount": "25.00", "payee": "A"},
    )
    assert r3.status_code == 201
    assert r3.json()["running_balance"] == "25.00"

    # Editing a non-last row reports the balance through that row (A=25 + B=40).
    b_id = r2.json()["id"]
    patched = await client.patch(
        f"/api/accounts/{acct['id']}/ledger/{b_id}",
        json={"amount": "40.00"},
    )
    assert patched.status_code == 200
    assert patched.json()["running_balance"] == "65.00"


async def test_ledger_pagination_tail_backward_forward(client) -> None:
    acct = await _create_account(client, "Paged", "checking")
    for i in range(5):
        r = await client.post(
            f"/api/accounts/{acct['id']}/ledger",
            json={"date": f"2026-05-0{i + 1}", "amount": "10.00", "payee": f"P{i}"},
        )
        assert r.status_code == 201

    # Tail (no cursor): the most recent window, ascending, anchored at the
    # newest rows. Older rows exist; no rows are newer.
    tail = await _ledger(client, acct["id"], limit=2)
    assert [e["payee"] for e in tail["entries"]] == ["P3", "P4"]
    assert tail["balance_before"] == "30.00"
    assert [e["running_balance"] for e in tail["entries"]] == ["40.00", "50.00"]
    assert tail["prev_cursor"] is not None
    assert tail["next_cursor"] is None

    # Backward: the window older than the tail's oldest row.
    older = await _ledger(client, acct["id"], limit=2, before=tail["prev_cursor"])
    assert [e["payee"] for e in older["entries"]] == ["P1", "P2"]
    assert older["balance_before"] == "10.00"
    assert [e["running_balance"] for e in older["entries"]] == ["20.00", "30.00"]
    # Rows exist both older (P0) and newer (P3/P4) than this window.
    assert older["prev_cursor"] is not None
    assert older["next_cursor"] is not None

    # Oldest window: nothing further back.
    oldest = await _ledger(client, acct["id"], limit=2, before=older["prev_cursor"])
    assert [e["payee"] for e in oldest["entries"]] == ["P0"]
    assert oldest["balance_before"] == "0.00"
    assert oldest["prev_cursor"] is None
    assert oldest["next_cursor"] is not None

    # Forward: the window newer than the older window's newest row.
    newer = await _ledger(client, acct["id"], limit=2, after=older["next_cursor"])
    assert [e["payee"] for e in newer["entries"]] == ["P3", "P4"]
    assert newer["balance_before"] == "30.00"
    assert newer["prev_cursor"] is not None
    assert newer["next_cursor"] is None

    # before + after together are rejected.
    resp = await client.get(
        f"/api/accounts/{acct['id']}/ledger",
        params={"before": tail["prev_cursor"], "after": tail["prev_cursor"]},
    )
    assert resp.status_code == 400


# ---- AC.7 -------------------------------------------------------------------


async def test_edit_imported_snapshots_override(client) -> None:
    acct = await _create_account(client, "Edited", "checking")
    await _commit(client, acct["id"], "bank_verbose.qfx")

    entries = (await _ledger(client, acct["id"]))["entries"]
    imported = next(e for e in entries if e["status"] == "imported")
    assert imported["source"] == "imported"

    # PATCH an imported entry -> status flips to imported_edited, originals kept.
    patch = await client.patch(
        f"/api/accounts/{acct['id']}/ledger/{imported['id']}",
        json={"amount": "-999.00", "payee": "EDITED PAYEE"},
    )
    assert patch.status_code == 200, patch.text
    edited = patch.json()
    assert edited["status"] == "imported_edited"
    assert edited["amount"] == "-999.00"
    assert edited["original_amount"] == imported["amount"]
    assert edited["original_payee"] == imported["payee"]
    # The snapshot retained the original imported FITID (a fixture value).
    assert edited["original_fitid"] in {
        "verbose-fixture-02",
        "verbose-fixture-01",
    }

    # Editing again keeps the original snapshot (first-edit-only retention).
    patch2 = await client.patch(
        f"/api/accounts/{acct['id']}/ledger/{imported['id']}",
        json={"payee": "Still Edited"},
    )
    assert patch2.status_code == 200
    assert patch2.json()["original_payee"] == imported["payee"]

    # Unedited imported rows stay "imported".
    other = (await _ledger(client, acct["id"]))["entries"]
    rest = [e for e in other if e["id"] != imported["id"]]
    assert all(e["status"] == "imported" for e in rest)


async def test_create_and_edit_manual(client) -> None:
    acct = await _create_account(client, "ManualEn", "checking")
    created = await client.post(
        f"/api/accounts/{acct['id']}/ledger",
        json={"date": "2026-03-01", "amount": "12.25", "payee": "Grocery"},
    )
    assert created.status_code == 201, created.text
    entry = created.json()
    assert entry["source"] == "manual"
    assert entry["status"] == "manual"

    patched = await client.patch(
        f"/api/accounts/{acct['id']}/ledger/{entry['id']}",
        json={"payee": "Market"},
    )
    assert patched.status_code == 200
    assert patched.json()["payee"] == "Market"
    assert patched.json()["status"] == "manual"


async def test_delete_ledger_entry(client) -> None:
    acct = await _create_account(client, "DeleteMe", "checking")
    created = await client.post(
        f"/api/accounts/{acct['id']}/ledger",
        json={"date": "2026-03-01", "amount": "1.00", "payee": "X"},
    )
    entry = created.json()
    dele = await client.delete(f"/api/accounts/{acct['id']}/ledger/{entry['id']}")
    assert dele.status_code == 204
    page = await _ledger(client, acct["id"])
    assert page["entries"] == []


# ---- ledger kind tabs + transfers (issue #0037) ------------------------------


async def test_withdrawal_and_deposit_sign_derived(client) -> None:
    acct = await _create_account(client, "SignA", "checking")
    wd = await client.post(
        f"/api/accounts/{acct['id']}/ledger",
        json={
            "date": "2026-04-01",
            "amount": "12.25",
            "payee": "Coffee",
            "kind": "withdrawal",
        },
    )
    assert wd.status_code == 201, wd.text
    assert wd.json()["amount"] == "-12.25"
    assert wd.json()["kind"] == "withdrawal"

    dep = await client.post(
        f"/api/accounts/{acct['id']}/ledger",
        json={
            "date": "2026-04-02",
            "amount": "300.00",
            "payee": "Paycheck",
            "kind": "deposit",
        },
    )
    assert dep.status_code == 201, dep.text
    assert dep.json()["amount"] == "300.00"
    assert dep.json()["kind"] == "deposit"


async def test_edit_keeps_sign_derived_from_kind(client) -> None:
    acct = await _create_account(client, "SignB", "checking")
    wd = await client.post(
        f"/api/accounts/{acct['id']}/ledger",
        json={
            "date": "2026-04-01",
            "amount": "12.25",
            "payee": "Coffee",
            "kind": "withdrawal",
        },
    )
    entry = wd.json()
    patched = await client.patch(
        f"/api/accounts/{acct['id']}/ledger/{entry['id']}",
        json={"amount": "15.00", "kind": "withdrawal"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["amount"] == "-15.00"
    assert patched.json()["kind"] == "withdrawal"


async def test_transfer_atomic_double_entry(client) -> None:
    from_acct = await _create_account(client, "FromA", "checking")
    to_acct = await _create_account(client, "ToA", "checking")
    created = await client.post(
        f"/api/accounts/{from_acct['id']}/ledger",
        json={
            "date": "2026-04-03",
            "amount": "100.00",
            "payee": "Transfer",
            "kind": "transfer",
            "to_account_id": to_acct["id"],
        },
    )
    assert created.status_code == 201, created.text
    from_row = created.json()
    assert from_row["amount"] == "-100.00"
    assert from_row["kind"] == "transfer"
    assert from_row["transfer"] is not None
    assert from_row["transfer"]["from_account_id"] == from_acct["id"]
    assert from_row["transfer"]["to_account_id"] == to_acct["id"]

    # The To leg landed in the destination account — positive and same link.
    to_page = await _ledger(client, to_acct["id"])
    assert len(to_page["entries"]) == 1
    to_row = to_page["entries"][0]
    assert to_row["amount"] == "100.00"
    assert to_row["kind"] == "transfer"
    assert to_row["transfer"]["id"] == from_row["transfer"]["id"]

    # The move nets to zero across the two legs.
    assert Decimal(from_row["amount"]) + Decimal(to_row["amount"]) == 0


async def test_transfer_rejects_equal_and_missing_to(client) -> None:
    acct = await _create_account(client, "FromF", "checking")
    same = await client.post(
        f"/api/accounts/{acct['id']}/ledger",
        json={
            "date": "2026-04-06",
            "amount": "10.00",
            "payee": "Transfer",
            "kind": "transfer",
            "to_account_id": acct["id"],
        },
    )
    assert same.status_code == 400
    missing = await client.post(
        f"/api/accounts/{acct['id']}/ledger",
        json={
            "date": "2026-04-06",
            "amount": "10.00",
            "payee": "Transfer",
            "kind": "transfer",
        },
    )
    assert missing.status_code == 400
    assert (await _ledger(client, acct["id"]))["entries"] == []


async def test_transfer_delete_removes_both_legs(client) -> None:
    from_acct = await _create_account(client, "FromD", "checking")
    to_acct = await _create_account(client, "ToD", "checking")
    created = await client.post(
        f"/api/accounts/{from_acct['id']}/ledger",
        json={
            "date": "2026-04-04",
            "amount": "50.00",
            "payee": "Transfer",
            "kind": "transfer",
            "to_account_id": to_acct["id"],
        },
    )
    from_row = created.json()
    dele = await client.delete(
        f"/api/accounts/{from_acct['id']}/ledger/{from_row['id']}"
    )
    assert dele.status_code == 204
    assert (await _ledger(client, from_acct["id"]))["entries"] == []
    assert (await _ledger(client, to_acct["id"]))["entries"] == []
    async with SessionFactory() as session:
        res = await session.execute(text("SELECT count(*) FROM transfers"))
        assert res.scalar_one() == 0


async def test_transfer_edit_rebalances_both_legs(client) -> None:
    from_acct = await _create_account(client, "FromE", "checking")
    to_acct = await _create_account(client, "ToE", "checking")
    created = await client.post(
        f"/api/accounts/{from_acct['id']}/ledger",
        json={
            "date": "2026-04-05",
            "amount": "100.00",
            "payee": "Transfer",
            "kind": "transfer",
            "to_account_id": to_acct["id"],
        },
    )
    from_row = created.json()
    patched = await client.patch(
        f"/api/accounts/{from_acct['id']}/ledger/{from_row['id']}",
        json={"amount": "250.00", "kind": "transfer"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["amount"] == "-250.00"
    to_page = await _ledger(client, to_acct["id"])
    assert len(to_page["entries"]) == 1
    assert to_page["entries"][0]["amount"] == "250.00"


# ---- AC.10 ------------------------------------------------------------------


async def test_credit_import(client) -> None:
    acct = await _create_account(client, "Card", "credit")
    preview = await _parse(client, "credit_singleline.qfx")
    assert preview["kind"] == "credit"

    summary = await _commit(client, acct["id"], "credit_singleline.qfx")
    assert summary["inserted_count"] == 3

    page = await _ledger(client, acct["id"])
    # credit rows are ordered by (date, id): 08-05, 08-10, 08-16.
    amounts = [e["amount"] for e in page["entries"]]
    assert amounts == ["50.00", "-500.00", "-2.66"]
    # opening = 1234.56 - (-452.66) = 1687.22; running ends at the ledger bal.
    assert [e["running_balance"] for e in page["entries"]] == [
        "1737.22",
        "1237.22",
        "1234.56",
    ]
    got = await client.get(f"/api/accounts/{acct['id']}")
    assert got.json()["opening_balance"] == "1687.22"
    assert got.json()["current_balance"] == "1234.56"
    # The import also records the bank-reported statement balance + its as-of date.
    assert got.json()["statement_balance"] == "1234.56"
    assert got.json()["statement_balance_asof"] == "2026-08-17"


async def test_credit_import_records_statement_balance(client) -> None:
    """AC.3 — importing a credit QFX records LEDGERBAL (as a negative owed) and
    its DTASOF date as the card's authoritative statement balance."""
    acct = await _create_account(client, "Chase Card", "credit")
    summary = await _commit(client, acct["id"], "chase_credit_cycle.qfx")
    assert summary["inserted_count"] == 4

    got = await client.get(f"/api/accounts/{acct['id']}")
    body = got.json()
    assert body["statement_balance"] == "-3920.50"
    assert body["statement_balance_asof"] == "2026-08-17"
    # A freshly-created credit card defaults its cycle to close-26 / due-24.
    assert body["statement_close_day"] == 26
    assert body["payment_due_day"] == 24


async def test_opening_balance_editable(client) -> None:
    acct = await _create_account(client, "Editable", "checking")
    # A manual-only account defaults to a $0 opening balance.
    created = await client.get(f"/api/accounts/{acct['id']}")
    assert created.json()["opening_balance"] == "0"

    # Seed a stub opening balance and confirm current_balance follows it.
    patched = await client.patch(
        f"/api/accounts/{acct['id']}", json={"opening_balance": "500.00"}
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["opening_balance"] == "500.00"
    assert patched.json()["current_balance"] == "500.00"

    # The ledger's first-page balance_before is now the opening balance.
    page = await _ledger(client, acct["id"])
    assert page["balance_before"] == "500.00"


async def test_money_import_reproduces_file_ending_balances(client) -> None:
    """A money commit anchors each resolved account's opening_balance at its
    file ``ACCT.amtOpen``, so the app's computed balance equals the file's
    official ending balance (opening + posted sum). A second import is refused
    without changing that balance (#0460)."""
    postings = [
        MoneyPosting(
            money_account="Wells Fargo",
            payee="Deposit",
            memo=None,
            amount="1452.15",
            date=date(2026, 1, 2),
            fitid="mny:1",
            check_num=None,
        ),
        MoneyPosting(
            money_account="Wells Fargo",
            payee="Debit",
            memo=None,
            amount="-100.00",
            date=date(2026, 1, 3),
            fitid="mny:2",
            check_num=None,
        ),
    ]
    services._MONEY_PARSE_CACHE["pid"] = ([], postings, {"Wells Fargo": "256.00"})
    async with SessionFactory() as session:
        await services.commit_money_import(session, "pid")

    accounts = {a["name"]: a for a in (await client.get("/api/accounts")).json()}
    wf = accounts["Wells Fargo"]
    # opening_balance = amtOpen (256.00); current = opening + sum(imported
    # postings) = 256.00 + (1452.15 - 100.00) = 1608.15 — the file's ending
    # balance.
    assert wf["opening_balance"] == "256.00"
    assert wf["current_balance"] == "1608.15"

    # A refused second import leaves both the opening and current balance intact.
    services._MONEY_PARSE_CACHE["pid"] = ([], postings, {"Wells Fargo": "256.00"})
    async with SessionFactory() as session:
        with pytest.raises(services.MoneyAlreadyImported):
            await services.commit_money_import(session, "pid")
    accounts2 = {a["name"]: a for a in (await client.get("/api/accounts")).json()}
    assert accounts2["Wells Fargo"]["opening_balance"] == "256.00"
    assert accounts2["Wells Fargo"]["current_balance"] == "1608.15"


# ---- bank and card statement formats ---------------------


STATEMENT_FIXTURES = [
    "apple_card.qfx",
    "chase_bank.qfx",
    "chase_credit.qfx",
    "checking.qfx",
    "quicken.qfx",
]


@pytest.mark.parametrize("filename", STATEMENT_FIXTURES)
async def test_statement_fixture_import_and_opening_balance(client, filename) -> None:
    """Statements import and anchor a correct client-side opening balance.

    Data-driven from the file itself: after a first import, the account's
    opening_balance must be ``ledger_balance - sum(transactions)``, the current
    balance must equal the statement's ledger balance, and the last running
    balance must land on it too.
    """
    stmt = parse_ofx(_fixture_bytes(filename).decode("utf-8", errors="replace"))
    acct = await _create_account(
        client,
        f"Fixture-{filename}",
        "credit" if stmt.kind == "credit" else "checking",
    )
    total = sum((t.amount for t in stmt.transactions), Decimal("0"))
    expected_opening = (
        stmt.ledger_balance - total if stmt.ledger_balance is not None else Decimal("0")
    )

    summary = await _commit(client, acct["id"], filename)
    assert summary["inserted_count"] == len(stmt.transactions)
    assert summary["skipped_count"] == 0

    # Compare numerically (the API stringifies; Decimal scale like 0 vs 0.00
    # should not fail the assertion). Credit-card statements must land on a
    # CREDIT account (not be mislabeled as checking).
    got = await client.get(f"/api/accounts/{acct['id']}")
    assert got.json()["kind"] == ("credit" if stmt.kind == "credit" else "checking")
    assert Decimal(got.json()["opening_balance"]) == expected_opening
    assert Decimal(got.json()["current_balance"]) == stmt.ledger_balance

    # The tail window ends at the account's newest row, so its final running
    # balance must land on the statement's ledger balance (whatever the size of
    # the file relative to the page limit).
    page = await _ledger(client, acct["id"], limit=200)
    last_running = page["entries"][-1]["running_balance"] if page["entries"] else "0"
    assert Decimal(last_running) == stmt.ledger_balance


async def test_credit_fixture_rejected_into_checking(client) -> None:
    """A credit-card QFX must not be imported into a bank (checking) account."""
    acct = await _create_account(client, "Wrong-Checking", "checking")
    resp = await client.post(
        "/api/import",
        files={
            "file": (
                "apple_card.qfx",
                _fixture_bytes("apple_card.qfx"),
                "application/qfx",
            )
        },
        data={"account_id": str(acct["id"])},
    )
    assert resp.status_code == 400, resp.text
    assert "credit account" in resp.json()["detail"].lower()


async def test_bank_fixture_rejected_into_credit(client) -> None:
    """A bank QFX must not be imported into a credit account."""
    acct = await _create_account(client, "Wrong-Credit", "credit")
    resp = await client.post(
        "/api/import",
        files={
            "file": ("checking.qfx", _fixture_bytes("checking.qfx"), "application/qfx")
        },
        data={"account_id": str(acct["id"])},
    )
    assert resp.status_code == 400, resp.text
    assert "checking or savings" in resp.json()["detail"].lower()


async def test_second_different_card_rejected_into_bound_account(client) -> None:
    """An account bound to one card must reject a different card's statement.

    Importing a second source would merge unrelated transactions under the
    same opening balance.
    """
    # Bind the account to the Apple Card source first.
    acct = await _create_account(client, "Bound-Card", "credit")
    summary = await _commit(client, acct["id"], "apple_card.qfx")
    assert summary["inserted_count"] > 0

    # A DIFFERENT credit card must be rejected, not silently merged.
    resp = await client.post(
        "/api/import",
        files={
            "file": (
                "chase_credit.qfx",
                _fixture_bytes("chase_credit.qfx"),
                "application/qfx",
            )
        },
        data={"account_id": str(acct["id"])},
    )
    assert resp.status_code == 400, resp.text
    detail = resp.json()["detail"].lower()
    assert "different" in detail

    # Nothing from the second card leaked into the account.
    page = await _ledger(client, acct["id"])
    assert len(page["entries"]) == summary["inserted_count"]


async def test_same_card_reimport_still_allowed(client) -> None:
    """Re-importing the SAME card into its bound account is allowed (dedup)."""
    acct = await _create_account(client, "Same-Card", "credit")
    first = await _commit(client, acct["id"], "apple_card.qfx")
    assert first["inserted_count"] > 0

    second = await _commit(client, acct["id"], "apple_card.qfx")
    assert second["inserted_count"] == 0
    assert second["skipped_count"] == first["inserted_count"]


async def test_same_bank_reimport_into_own_account_allowed(client) -> None:
    """A bank account bound to one routing/acct stays importable (dedup)."""
    acct = await _create_account(client, "Same-Bank", "checking")
    first = await _commit(client, acct["id"], "checking.qfx")
    assert first["inserted_count"] > 0
    second = await _commit(client, acct["id"], "checking.qfx")
    assert second["inserted_count"] == 0


async def test_distinct_bank_sources_need_distinct_accounts(client) -> None:
    """Two different bank sources must not share one account either."""
    acct = await _create_account(client, "One-Bank", "checking")
    await _commit(client, acct["id"], "checking.qfx")

    # A DIFFERENT bank source (different routing/acct) is rejected.
    resp = await client.post(
        "/api/import",
        files={
            "file": ("quicken.qfx", _fixture_bytes("quicken.qfx"), "application/qfx")
        },
        data={"account_id": str(acct["id"])},
    )
    assert resp.status_code == 400, resp.text


# ---- misc / health ----------------------------------------------------------


async def test_health_against_real_database(client) -> None:
    resp = await client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["db_ok"] is True
    assert body["agent_sql"]["active"] == 0


# ---- Bills & Deposits: payees / tags / recurring (Phase 0) ------------------


async def _create_payee(client, name: str) -> dict:
    resp = await client.post("/api/payees", json={"name": name})
    assert resp.status_code in (200, 201), resp.text
    return resp.json()


async def test_payee_find_or_create_case_insensitive(client) -> None:
    created = await _create_payee(client, "Acme Corp")
    assert created["name"] == "Acme Corp"

    # Same name, different case -> existing payee, not a duplicate.
    same = await _create_payee(client, "acme corp")
    assert same["id"] == created["id"]

    another = await _create_payee(client, "Other")
    assert another["id"] != created["id"]

    listed = await client.get("/api/payees")
    assert len(listed.json()) == 2
    assert {p["name"] for p in listed.json()} == {"Acme Corp", "Other"}

    filtered = await client.get("/api/payees", params={"q": "acme"})
    assert [p["name"] for p in filtered.json()] == ["Acme Corp"]


# ---- tag color / usage / delete ----------------------------------------------


async def test_recurring_create_and_grid(client) -> None:
    acct = await _create_account(client, "Grid Bank", "checking")
    payee = await _create_payee(client, "Acme Electric")

    payload = {
        "kind": "bill",
        "payee_id": payee["id"],
        "account_id": acct["id"],
        "amount": "85.25",
        "frequency": "monthly",
        "next_date": "2026-02-15",
    }
    created = await client.post("/api/recurring", json=payload)
    assert created.status_code == 201, created.text
    row = created.json()
    assert row["payee"] == "Acme Electric"
    assert row["frequency_label"] == "Monthly"
    assert row["frequency"] == "monthly"
    assert row["due_date"] == "2026-02-15"
    assert row["occurrence_status"] == "pending"
    assert row["scheduled_amount"] == "85.25"
    assert row["amount"] == "85.25"
    assert row["kind"] == "bill"
    # No entered occurrence yet -> no posted activity.
    assert row["last_posted"] is None

    gridded = await client.get("/api/recurring")
    assert len(gridded.json()) == 1
    assert gridded.json()[0]["id"] == row["id"]

    single = await client.get(f"/api/recurring/{row['id']}")
    assert single.status_code == 200
    assert single.json()["payee"] == "Acme Electric"


async def test_recurring_grid_lists_soonest_due_first(client) -> None:
    """The list order the reconciliation match picker renders: soonest due
    first, so the due-now series is the first candidate (#0243)."""
    acct = await _create_account(client, "Order Bank", "checking")
    for name, next_date in (
        ("Far Utility", "2026-06-01"),
        ("Near Utility", "2026-02-01"),
        ("Mid Utility", "2026-04-01"),
    ):
        payee = await _create_payee(client, name)
        created = await client.post(
            "/api/recurring",
            json={
                "kind": "bill",
                "payee_id": payee["id"],
                "account_id": acct["id"],
                "amount": "10.00",
                "frequency": "monthly",
                "next_date": next_date,
            },
        )
        assert created.status_code == 201, created.text

    gridded = await client.get("/api/recurring")
    assert [row["payee"] for row in gridded.json()] == [
        "Near Utility",
        "Mid Utility",
        "Far Utility",
    ]


async def test_recurring_deposit_kind(client) -> None:
    acct = await _create_account(client, "Deposit Bank", "checking")
    payee = await _create_payee(client, "Payroll")

    payload = {
        "kind": "deposit",
        "payee_id": payee["id"],
        "account_id": acct["id"],
        "amount": "1500.00",
        "frequency": "biweekly",
        "next_date": "2026-03-01",
    }
    created = await client.post("/api/recurring", json=payload)
    assert created.status_code == 201, created.text
    assert created.json()["kind"] == "deposit"
    assert created.json()["frequency_label"] == "Every other week"
    assert created.json()["scheduled_amount"] == "1500.00"


async def test_recurring_credit_account_rejected(client) -> None:
    card = await _create_account(client, "Card", "credit")
    payee = await _create_payee(client, "Spender")

    payload = {
        "kind": "bill",
        "payee_id": payee["id"],
        "account_id": card["id"],
        "amount": "10.00",
        "frequency": "monthly",
        "next_date": "2026-02-15",
    }
    resp = await client.post("/api/recurring", json=payload)
    assert resp.status_code == 400, resp.text
    assert "bank account" in resp.json()["detail"].lower()


async def test_recurring_bad_frequency_rejected(client) -> None:
    acct = await _create_account(client, "Bad Freq", "checking")
    payee = await _create_payee(client, "Whoever")

    payload = {
        "kind": "bill",
        "payee_id": payee["id"],
        "account_id": acct["id"],
        "amount": "10.00",
        "frequency": "not-a-frequency",
        "next_date": "2026-02-15",
    }
    resp = await client.post("/api/recurring", json=payload)
    assert resp.status_code == 400, resp.text


async def test_recurring_missing_payee_404(client) -> None:
    acct = await _create_account(client, "No Payee", "checking")
    payload = {
        "kind": "bill",
        "payee_id": 999999,
        "account_id": acct["id"],
        "amount": "10.00",
        "frequency": "monthly",
        "next_date": "2026-02-15",
    }
    resp = await client.post("/api/recurring", json=payload)
    assert resp.status_code == 404, resp.text


async def test_recurring_update_syncs_pending_occurrence(client) -> None:
    acct = await _create_account(client, "Update Bank", "checking")
    payee = await _create_payee(client, "HOA")

    payload = {
        "kind": "bill",
        "payee_id": payee["id"],
        "account_id": acct["id"],
        "amount": "50.00",
        "frequency": "monthly",
        "next_date": "2026-02-15",
    }
    created = (await client.post("/api/recurring", json=payload)).json()

    patched = await client.patch(
        f"/api/recurring/{created['id']}",
        json={"amount": "60.00", "next_date": "2026-03-15"},
    )
    assert patched.status_code == 200, patched.text
    updated = patched.json()
    assert updated["amount"] == "60.00"
    assert updated["next_date"] == "2026-03-15"
    # The pending occurrence follows the edited series.
    assert updated["scheduled_amount"] == "60.00"
    assert updated["due_date"] == "2026-03-15"


async def test_recurring_soft_delete_removes_from_grid(client) -> None:
    acct = await _create_account(client, "Delete Grid", "checking")
    payee = await _create_payee(client, "Gym")

    payload = {
        "kind": "bill",
        "payee_id": payee["id"],
        "account_id": acct["id"],
        "amount": "20.00",
        "frequency": "monthly",
        "next_date": "2026-02-15",
    }
    created = (await client.post("/api/recurring", json=payload)).json()

    dele = await client.delete(f"/api/recurring/{created['id']}")
    assert dele.status_code == 204

    # Removed from the grid but still retrievable by id (historical retention).
    gridded = await client.get("/api/recurring")
    assert gridded.json() == []
    single = await client.get(f"/api/recurring/{created['id']}")
    assert single.status_code == 200
    assert single.json()["active"] is False

    # Deleting a missing row -> 404.
    missing = await client.delete("/api/recurring/999999")
    assert missing.status_code == 404


async def test_recurring_skip_earliest_advances(client) -> None:
    acct = await _create_account(client, "Skip Bank", "checking")
    payee = await _create_payee(client, "Skipper")

    created = (
        await client.post(
            "/api/recurring",
            json={
                "kind": "bill",
                "payee_id": payee["id"],
                "account_id": acct["id"],
                "amount": "30.00",
                "frequency": "monthly",
                "next_date": "2026-02-01",
            },
        )
    ).json()

    skipped = await client.post(
        f"/api/recurring/{created['id']}/skip", json={"mode": "earliest"}
    )
    assert skipped.status_code == 200, skipped.text
    row = skipped.json()
    # The skipped occurrence during February advances the pointer to March.
    assert row["due_date"] == "2026-03-01"
    assert row["next_date"] == "2026-03-01"
    assert row["occurrence_status"] == "pending"

    # The skipped occurrence is retained (soft skip) — the grid still shows one.
    gridded = await client.get("/api/recurring")
    assert len(gridded.json()) == 1


async def test_recurring_skip_overdue_includes_lazily_generated_dates(
    client, monkeypatch
) -> None:
    monkeypatch.setattr(clock, "today", lambda: date(2026, 2, 10))
    acct = await _create_account(client, "Skip Overdue", "checking")
    payee = await _create_payee(client, "Late")

    created = (
        await client.post(
            "/api/recurring",
            json={
                "kind": "deposit",
                "payee_id": payee["id"],
                "account_id": acct["id"],
                "amount": "100.00",
                "frequency": "monthly",
                "next_date": "2026-01-01",
            },
        )
    ).json()

    skipped = await client.post(
        f"/api/recurring/{created['id']}/skip", json={"mode": "overdue"}
    )
    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["due_date"] == "2026-03-01"


async def test_recurring_skip_missing_404(client) -> None:
    resp = await client.post("/api/recurring/999999/skip", json={"mode": "earliest"})
    assert resp.status_code == 404


async def test_recurring_last_posted_from_entered_occurrence(client) -> None:
    """``GET /api/recurring`` surfaces last_posted from an entered occurrence."""
    from datetime import date

    from sqlalchemy import select

    from app.db import SessionFactory
    from app.models import (
        EntrySource,
        LedgerEntry,
        OccurrenceStatus,
        RecurringOccurrence,
    )

    acct = await _create_account(client, "Posted Bank", "checking")
    payee = await _create_payee(client, "Posted Co")
    row = (
        await client.post(
            "/api/recurring",
            json={
                "kind": "bill",
                "payee_id": payee["id"],
                "account_id": acct["id"],
                "amount": "40.00",
                "frequency": "monthly",
                "next_date": "2026-05-01",
            },
        )
    ).json()

    # The create API already materialized the seq-0 occurrence as pending. Simulate
    # the Enter-in-ledger path (Phase 3): link it to a real ledger entry and mark
    # it entered, then confirm the grid reports its posted date.
    async with SessionFactory() as session:
        entry = LedgerEntry(
            account_id=acct["id"],
            date=date(2026, 4, 10),
            amount=Decimal("-40.00"),
            payee="Posted Co",
            source=EntrySource.MANUAL,
        )
        session.add(entry)
        await session.flush()
        result = await session.execute(
            select(RecurringOccurrence)
            .where(RecurringOccurrence.item_id == row["id"])
            .order_by(RecurringOccurrence.seq)
            .limit(1)
        )
        occ = result.scalar_one()
        occ.status = OccurrenceStatus.ENTERED
        # A resolved occurrence records the amount it was due at (#0318).
        occ.scheduled_amount = Decimal("40.00")
        occ.ledger_entry_id = entry.id
        await session.commit()

    gridded = await client.get("/api/recurring")
    assert gridded.json()[0]["last_posted"] == "2026-04-10"


# ---- Phase 3: enter in ledger ------------------------------------------------


async def test_recurring_enter_creates_signed_row_and_advances(client) -> None:
    """Entering a bill writes a negative manual ledger row, links it, and
    advances the series' pointer to the next occurrence."""
    from sqlalchemy import select

    from app.db import SessionFactory
    from app.models import (
        LedgerEntry,
        LedgerOccurrenceLink,
        LinkSource,
        LinkStatus,
        OccurrenceStatus,
        RecurringOccurrence,
    )

    acct = await _create_account(client, "Enter Bank", "checking")
    payee = await _create_payee(client, "Enter Co")
    row = (
        await client.post(
            "/api/recurring",
            json={
                "kind": "bill",
                "payee_id": payee["id"],
                "account_id": acct["id"],
                "amount": "85.25",
                "frequency": "monthly",
                "next_date": "2026-02-15",
            },
        )
    ).json()

    entered = await client.post(
        f"/api/recurring/{row['id']}/enter",
        json={
            "account_id": acct["id"],
            "date": "2026-02-15",
            "amount": "85.25",
            "payee_id": payee["id"],
        },
    )
    assert entered.status_code == 200, entered.text
    refreshed = entered.json()
    # The February occurrence is consumed; the pointer moves to March.
    assert refreshed["due_date"] == "2026-03-15"
    assert refreshed["next_date"] == "2026-03-15"
    assert refreshed["occurrence_status"] == "pending"
    # Entered money is "money that moved" — last_posted reflects the row date.
    assert refreshed["last_posted"] == "2026-02-15"

    async with SessionFactory() as session:
        entries = (
            (
                await session.execute(
                    select(LedgerEntry)
                    .where(LedgerEntry.account_id == acct["id"])
                    .order_by(LedgerEntry.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(entries) == 1
        # Bills are signed negative.
        assert entries[0].amount == Decimal("-85.25")
        assert entries[0].payee == "Enter Co"
        assert entries[0].date == date(2026, 2, 15)
        assert entries[0].source.value == "manual"

        occs = (
            (
                await session.execute(
                    select(RecurringOccurrence)
                    .where(RecurringOccurrence.item_id == row["id"])
                    .order_by(RecurringOccurrence.seq)
                )
            )
            .scalars()
            .all()
        )
        assert len(occs) == 2
        assert occs[0].status == OccurrenceStatus.ENTERED
        assert occs[0].ledger_entry_id == entries[0].id
        assert occs[1].status == OccurrenceStatus.PENDING
        assert occs[1].seq == 1
        assert occs[1].due_date == date(2026, 3, 15)

        links = (await session.execute(select(LedgerOccurrenceLink))).scalars().all()
        assert len(links) == 1
        assert links[0].ledger_entry_id == entries[0].id
        assert links[0].occurrence_id == occs[0].id
        assert links[0].source == LinkSource.MANUAL
        assert links[0].status == LinkStatus.ACCEPTED


async def test_recurring_enter_deposit_signed_positive(client) -> None:
    acct = await _create_account(client, "Enter Deposit", "checking")
    payee = await _create_payee(client, "Payroll")
    row = (
        await client.post(
            "/api/recurring",
            json={
                "kind": "deposit",
                "payee_id": payee["id"],
                "account_id": acct["id"],
                "amount": "1500.00",
                "frequency": "biweekly",
                "next_date": "2026-03-01",
            },
        )
    ).json()

    entered = await client.post(
        f"/api/recurring/{row['id']}/enter",
        json={
            "account_id": acct["id"],
            "date": "2026-03-01",
            "amount": "1500.00",
            "payee_id": payee["id"],
        },
    )
    assert entered.status_code == 200, entered.text

    from sqlalchemy import select

    from app.db import SessionFactory
    from app.models import LedgerEntry

    async with SessionFactory() as session:
        entry = (
            await session.execute(
                select(LedgerEntry).where(LedgerEntry.account_id == acct["id"])
            )
        ).scalar_one()
        # Deposits are signed positive.
        assert entry.amount == Decimal("1500.00")


async def test_recurring_enter_per_occurrence_override(client) -> None:
    """Overrides (account/date/amount) land on the ledger row only; the series
    keeps its own schedule."""
    from sqlalchemy import select

    from app.db import SessionFactory
    from app.models import LedgerEntry, RecurringItem

    acct = await _create_account(client, "Override Bank", "checking")
    other = await _create_account(client, "Savings Acct", "savings")
    payee = await _create_payee(client, "Override Co")
    row = (
        await client.post(
            "/api/recurring",
            json={
                "kind": "bill",
                "payee_id": payee["id"],
                "account_id": acct["id"],
                "amount": "100.00",
                "frequency": "monthly",
                "next_date": "2026-02-01",
            },
        )
    ).json()

    entered = await client.post(
        f"/api/recurring/{row['id']}/enter",
        json={
            "account_id": other["id"],
            "date": "2026-02-02",
            "amount": "99.50",
            "payee_id": payee["id"],
        },
    )
    assert entered.status_code == 200, entered.text
    refreshed = entered.json()
    # Series amount and account are unchanged.
    assert refreshed["amount"] == "100.00"
    assert refreshed["account_id"] == acct["id"]

    async with SessionFactory() as session:
        entry = (
            await session.execute(
                select(LedgerEntry).where(LedgerEntry.account_id == other["id"])
            )
        ).scalar_one()
        # The override signed by kind landed on the row with the overridden date.
        assert entry.amount == Decimal("-99.50")
        assert entry.date == date(2026, 2, 2)

        item = (
            await session.execute(
                select(RecurringItem).where(RecurringItem.id == row["id"])
            )
        ).scalar_one()
        assert item.account_id == acct["id"]
        assert item.amount == Decimal("100.00")


async def test_recurring_enter_decrements_remaining_and_ends(client) -> None:
    from sqlalchemy import select

    from app.db import SessionFactory
    from app.models import RecurringItem, RecurringOccurrence

    acct = await _create_account(client, "Finite Bank", "checking")
    payee = await _create_payee(client, "Finite Co")
    row = (
        await client.post(
            "/api/recurring",
            json={
                "kind": "bill",
                "payee_id": payee["id"],
                "account_id": acct["id"],
                "amount": "20.00",
                "frequency": "monthly",
                "next_date": "2026-02-01",
                "remaining_count": 2,
            },
        )
    ).json()

    # First enter: remaining 2 -> 1; the next occurrence (seq 1) materializes.
    first = await client.post(
        f"/api/recurring/{row['id']}/enter",
        json={
            "account_id": acct["id"],
            "date": "2026-02-01",
            "amount": "20.00",
            "payee_id": payee["id"],
        },
    )
    assert first.status_code == 200, first.text
    assert first.json()["due_date"] == "2026-03-01"
    assert first.json()["remaining_count"] == 1

    # Second enter: remaining 1 -> 0; the series ends with no successor.
    second = await client.post(
        f"/api/recurring/{row['id']}/enter",
        json={
            "account_id": acct["id"],
            "date": "2026-03-01",
            "amount": "20.00",
            "payee_id": payee["id"],
        },
    )
    assert second.status_code == 200, second.text
    assert second.json()["due_date"] is None
    assert second.json()["remaining_count"] == 0

    async with SessionFactory() as session:
        item = (
            await session.execute(
                select(RecurringItem).where(RecurringItem.id == row["id"])
            )
        ).scalar_one()
        assert item.remaining_count == 0
        occs = (
            (
                await session.execute(
                    select(RecurringOccurrence)
                    .where(RecurringOccurrence.item_id == row["id"])
                    .order_by(RecurringOccurrence.seq)
                )
            )
            .scalars()
            .all()
        )
        # Exactly two occurrences — both entered, none materialized for seq 2.
        assert len(occs) == 2


async def test_recurring_enter_missing_404_and_no_pending_400(client) -> None:
    resp = await client.post(
        "/api/recurring/999999/enter",
        json={
            "account_id": 1,
            "date": "2026-02-01",
            "amount": "10.00",
            "payee_id": 1,
        },
    )
    assert resp.status_code == 404

    acct = await _create_account(client, "No Pending", "checking")
    payee = await _create_payee(client, "Once Co")
    row = (
        await client.post(
            "/api/recurring",
            json={
                "kind": "bill",
                "payee_id": payee["id"],
                "account_id": acct["id"],
                "amount": "10.00",
                "frequency": "once",
                "next_date": "2026-02-01",
            },
        )
    ).json()
    # A one-time series never materializes a successor, so a second enter has
    # no pending occurrence -> 400.
    ok = await client.post(
        f"/api/recurring/{row['id']}/enter",
        json={
            "account_id": acct["id"],
            "date": "2026-02-01",
            "amount": "10.00",
            "payee_id": payee["id"],
        },
    )
    assert ok.status_code == 200, ok.text
    second = await client.post(
        f"/api/recurring/{row['id']}/enter",
        json={
            "account_id": acct["id"],
            "date": "2026-02-02",
            "amount": "10.00",
            "payee_id": payee["id"],
        },
    )
    assert second.status_code == 400, second.text


# ---- Phase 4: import from Microsoft Money -------------------------------------


def _money_series(account_name: str = "Checking"):
    return [
        MoneySeriesRow(
            kind="bill",
            payee="Acme Power",
            amount="123.45",
            frequency="monthly",
            frequency_label="Monthly",
            next_due=date(2026, 9, 1),
            last_posted=date(2026, 8, 1),
            long_unpaid=False,
            money_account=account_name,
        ),
        MoneySeriesRow(
            kind="deposit",
            payee="Payroll",
            amount="2500.00",
            frequency="biweekly",
            frequency_label="Every other week",
            next_due=date(2026, 9, 4),
            last_posted=date(2026, 8, 21),
            long_unpaid=False,
            money_account=account_name,
        ),
    ]


def _patch_parser(monkeypatch) -> None:
    """Stub the Money parser so the REST contract runs without a JVM/.mny."""
    monkeypatch.setattr(
        services.importmoney,
        "parse_money_all",
        lambda _data, _pw: services.importmoney.MoneyParse(
            series=_money_series(), postings=[]
        ),
    )


async def test_money_import_parse_commit(monkeypatch, client) -> None:
    _patch_parser(monkeypatch)
    # A same-named "Checking" account does not exist yet, so the automatic
    # mapping will CREATE it on commit.
    await _create_account(client, "Everyday Checking", "checking")

    files = {"file": ("upload.mny", b"mny-bytes", "application/octet-stream")}
    resp = await client.post(
        "/api/import-money/parse", files=files, data={"password": "not-the-real-pw"}
    )
    assert resp.status_code == 200, resp.text
    preview = resp.json()
    assert preview["bill_count"] == 1
    assert preview["deposit_count"] == 1
    assert preview["register_count"] == 0
    # Per-account preview reports create-vs-reuse (server-computed, no mapping).
    assert preview["accounts"] == [
        {
            "name": "Checking",
            "bill_count": 1,
            "deposit_count": 1,
            "posting_count": 0,
            "reused_account_id": None,
        }
    ]
    # The password never leaks into the response (Model B, env-only into JVM).
    assert "not-the-real-pw" not in resp.text
    parse_id = preview["parse_id"]

    # Commit needs only the parse id — account resolution is automatic.
    resp = await client.post("/api/import-money/commit", json={"parse_id": parse_id})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["created_count"] == 2
    assert data["accounts"][0]["created"] is True
    assert data["accounts"][0]["created_count"] == 2

    grid = (await client.get("/api/recurring")).json()
    payees = {r["payee"] for r in grid}
    assert {"Acme Power", "Payroll"} <= payees

    # The commit created a new "Checking" account (no same-named one existed).
    accts = (await client.get("/api/accounts")).json()
    assert any(a["name"] == "Checking" and a["kind"] == "checking" for a in accts)


async def test_money_import_reuses_same_named_account(monkeypatch, client) -> None:
    _patch_parser(monkeypatch)
    existing = await _create_account(client, "Checking", "checking")

    files = {"file": ("upload.mny", b"mny-bytes", "application/octet-stream")}
    resp = await client.post(
        "/api/import-money/parse", files=files, data={"password": "pw"}
    )
    assert resp.status_code == 200, resp.text
    preview = resp.json()
    # The same-named app account is reported for reuse, not creation.
    assert preview["accounts"][0]["reused_account_id"] == existing["id"]

    resp = await client.post(
        "/api/import-money/commit", json={"parse_id": preview["parse_id"]}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["accounts"][0]["account_id"] == existing["id"]
    again = await client.post(
        "/api/import-money/parse", files=files, data={"password": "pw"}
    )
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "money_already_imported"

    accts = (await client.get("/api/accounts")).json()
    same_named = [a for a in accts if a["name"] == "Checking"]
    assert len(same_named) == 1  # reused, never duplicated


async def test_money_import_commit_missing_parse_is_404(monkeypatch, client) -> None:
    _patch_parser(monkeypatch)
    resp = await client.post(
        "/api/import-money/commit", json={"parse_id": "does-not-exist"}
    )
    assert resp.status_code == 404, resp.text


async def test_money_import_credit_target_is_400(monkeypatch, client) -> None:
    _patch_parser(monkeypatch)
    # A same-named app account that is a CREDIT account resolves for reuse, but
    # a schedule cannot attach to a credit account — series creation fails and
    # the commit surfaces a 400.
    await _create_account(client, "Checking", "credit")
    files = {"file": ("upload.mny", b"mny-bytes", "application/octet-stream")}
    preview = (
        await client.post(
            "/api/import-money/parse", files=files, data={"password": "pw"}
        )
    ).json()
    resp = await client.post(
        "/api/import-money/commit", json={"parse_id": preview["parse_id"]}
    )
    assert resp.status_code == 400, resp.text
    assert "bank account" in resp.text


# ---- Cross-source dedup: QFX after a Money import ---------------------------


async def test_qfx_after_money_import_dedups_by_content(monkeypatch, client) -> None:
    """A QFX committed after the *same* history came in from the Money file must
    not duplicate it.

    The Money register and the bank QFX describe the same transactions but
    share no key: Money rows carry ``fitid = "mny:<htrn>"`` while the OFX rows
    carry the bank's own FITID. FITID-only dedup therefore
    treats every QFX row as new and doubles the ledger. Import planning must
    also recognise an already-present ``(account, date, signed-amount)`` row and
    skip it.
    """
    acct = await _create_account(client, "Checking", "checking")

    # Generate Money postings from the same synthetic QFX transactions.
    filename = "bank_verbose.qfx"
    stmt = parse_ofx(_fixture_bytes(filename).decode())
    postings = [
        MoneyPosting(
            money_account="Checking",
            payee=t.name,
            memo=t.memo,
            amount=str(t.amount),
            date=t.date,
            fitid=f"mny:{i}",
            check_num=t.check_num,
        )
        for i, t in enumerate(stmt.transactions)
    ]
    n = len(postings)
    assert n > 0

    def fake_parse(_data, _pw) -> services.importmoney.MoneyParse:
        return services.importmoney.MoneyParse(series=[], postings=postings)

    monkeypatch.setattr(services.importmoney, "parse_money_all", fake_parse)

    files = {"file": ("upload.mny", b"mny-bytes", "application/octet-stream")}
    preview = (
        await client.post(
            "/api/import-money/parse", files=files, data={"password": "pw"}
        )
    ).json()
    commit = (
        await client.post(
            "/api/import-money/commit", json={"parse_id": preview["parse_id"]}
        )
    ).json()
    # The postings resolve to the pre-created bank "Checking" account.
    assert commit["accounts"][0]["account_id"] == acct["id"]
    assert commit["ledger_entries_inserted"] == n

    before = await _ledger(client, acct["id"], limit=200)
    assert len(before["entries"]) == n

    # Commit the very same history again, this time as the bank's QFX file.
    summary = await _commit(client, acct["id"], filename)

    # Every QFX row is already present (from the Money import) -> nothing new.
    assert summary["inserted_count"] == 0, summary
    assert summary["skipped_count"] == n, summary
    after = await _ledger(client, acct["id"], limit=200)
    assert len(after["entries"]) == n


# ---- Phase 5: import matching (auto-proposed reconciliation links) ----------


async def test_import_proposes_schedule_link_for_matching_entry(client) -> None:
    """Committing a bank import proposes an auto link when an imported entry
    confidently matches a scheduled series in the same account."""
    from sqlalchemy import select

    from app.db import SessionFactory
    from app.models import (
        LedgerEntry,
        LedgerOccurrenceLink,
        LinkSource,
        LinkStatus,
        RecurringOccurrence,
    )

    acct = await _create_account(client, "Match Bank", "checking")
    payee = await _create_payee(client, "First Guild")
    series = (
        await client.post(
            "/api/recurring",
            json={
                "kind": "deposit",
                "payee_id": payee["id"],
                "account_id": acct["id"],
                "amount": "2043.52",
                "frequency": "once",
                "next_date": "2026-08-14",
            },
        )
    ).json()

    # The fixture's +2043.52 "Deposit First Guild" entry should match the
    # deposit series (same account, sign, amount, near due date). Import it.
    await _commit(client, acct["id"], "bank_verbose.qfx")

    async with SessionFactory() as session:
        links = (await session.execute(select(LedgerOccurrenceLink))).scalars().all()
        assert len(links) == 1
        link = links[0]
        assert link.source == LinkSource.AUTO
        assert link.status == LinkStatus.PROPOSED
        entry = await session.get(LedgerEntry, link.ledger_entry_id)
        assert entry is not None
        assert entry.payee == "Deposit First Guild"
        assert entry.source.value == "imported"
        occ = await session.get(RecurringOccurrence, link.occurrence_id)
        assert occ is not None
        assert occ.item_id == series["id"]

        # The unmatched -30.00 "Withdrawal VENMO" entry got no proposal.
        unmatched = (
            (
                await session.execute(
                    select(LedgerEntry).where(
                        LedgerEntry.account_id == acct["id"],
                        LedgerEntry.payee == "Withdrawal VENMO",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(unmatched) == 1
        entry_links = (
            (
                await session.execute(
                    select(LedgerOccurrenceLink).where(
                        LedgerOccurrenceLink.ledger_entry_id == unmatched[0].id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert entry_links == []


# ---- Issue #0035: import matches an unreconciled manual entry -----------------


async def _create_manual_entry(client, account_id, date, amount, payee):
    resp = await client.post(
        f"/api/accounts/{account_id}/ledger",
        json={"date": date, "amount": amount, "payee": payee},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def test_manual_import_match_proposed_then_accept_deletes_manual(
    client,
) -> None:
    """Issue #0035: a QFX row that matches a manually-entered entry is imported
    (not silently swallowed) and proposed; Accept deletes the manual copy so the
    bank's imported row is the single record."""
    from sqlalchemy import select

    from app.db import SessionFactory
    from app.models import LedgerEntry, LedgerEntryLink, LinkStatus

    acct = await _create_account(client, "Manual Match", "checking")

    # The user typed this by hand; the QFX row for the same money is -30.00
    # "Withdrawal VENMO" dated 2026-08-10.
    await _create_manual_entry(
        client, acct["id"], "2026-08-10", "-30.00", "Withdrawal VENMO"
    )

    # With manual rows excluded from the content-dedup set, this row is imported
    # (not silently skipped) even though (date, signed-amount) is already held.
    await _commit(client, acct["id"], "bank_verbose.qfx")

    page = await _ledger(client, acct["id"])
    # The manual entry still exists (proposal not yet accepted)...
    imported = next(
        e
        for e in page["entries"]
        if e["source"] == "imported" and e["payee"] == "Withdrawal VENMO"
    )
    assert imported["manual_match"]["status"] == "proposed"
    assert imported["manual_match"]["manual_payee"] == "Withdrawal VENMO"

    # Accept: the manual copy is deleted, the imported row becomes the record.
    resp = await client.post(
        f"/api/accounts/{acct['id']}/ledger/{imported['id']}/reconcile/manual-accept"
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["manual_match"]["status"] == "accepted"
    assert body["manual_match"]["manual_entry_id"] is None

    async with SessionFactory() as session:
        # The manual entry is gone; only the imported -30.00 row remains.
        entries = (
            (
                await session.execute(
                    select(LedgerEntry).where(
                        LedgerEntry.account_id == acct["id"],
                        LedgerEntry.payee == "Withdrawal VENMO",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(entries) == 1
        assert entries[0].source.value == "imported"
        links = (
            (
                await session.execute(
                    select(LedgerEntryLink).where(
                        LedgerEntryLink.imported_entry_id == imported["id"],
                        LedgerEntryLink.status == LinkStatus.ACCEPTED.value,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(links) == 1
        assert links[0].manual_entry_id is None


async def test_manual_import_match_unmatch_keeps_both_rows(client) -> None:
    """Issue #0035 Unmatch: declining the proposal keeps the imported and manual
    rows as separate transactions (nothing is deleted)."""
    from sqlalchemy import select

    from app.db import SessionFactory
    from app.models import LedgerEntry

    acct = await _create_account(client, "Manual Unmatch", "checking")
    await _create_manual_entry(
        client, acct["id"], "2026-08-14", "2043.52", "Deposit First Guild"
    )
    await _commit(client, acct["id"], "bank_verbose.qfx")

    page = await _ledger(client, acct["id"])
    imported = next(
        e
        for e in page["entries"]
        if e["source"] == "imported" and e["manual_match"] is not None
    )
    assert imported["payee"] == "Deposit First Guild"
    assert imported["manual_match"]["status"] == "proposed"

    resp = await client.post(
        f"/api/accounts/{acct['id']}/ledger/{imported['id']}/reconcile/manual-unmatch"
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["manual_match"] is None  # proposal declined -> no match

    async with SessionFactory() as session:
        entries = (
            await session.execute(
                select(LedgerEntry).where(
                    LedgerEntry.account_id == acct["id"],
                    LedgerEntry.payee == "Deposit First Guild",
                )
            )
        ).scalars()
        all_entries = list(entries)
        # Both the manual and the imported row remain, distinct sources.
        assert len(all_entries) == 2
        assert {e.source.value for e in all_entries} == {"manual", "imported"}


# ---- Phase 6: ledger reconciliation (accept / reject / manual match) --------


async def _reconcile_bill_setup(client, name: str, label_id: int | None = None):
    """Account + a monthly bill series, with bank_verbose imported.

    Returns (account, series, venmo_entry) where ``venmo_entry`` is the
    imported negative (-30.00) "Withdrawal VENMO" ledger row (unmatched).
    """
    acct = await _create_account(client, name, "checking")
    payee = await _create_payee(client, "Rent Co")
    recurring_payload = {
        "kind": "bill",
        "payee_id": payee["id"],
        "account_id": acct["id"],
        "amount": "1000.00",
        "frequency": "monthly",
        "next_date": "2026-08-15",
        "label_id": label_id,
    }
    series = (await client.post("/api/recurring", json=recurring_payload)).json()
    await _commit(client, acct["id"], "bank_verbose.qfx")
    ledger = await _ledger(client, acct["id"])
    venmo = next(e for e in ledger["entries"] if e["payee"] == "Withdrawal VENMO")
    assert venmo["reconciliation"] is None  # unmatched by default
    return acct, series, venmo


async def test_reconcile_manual_match_then_accept_advances_and_keeps_bank(
    client,
) -> None:
    """Manual match to a bill proposes a link; Accept enters the occurrence,
    advances the series, and never overwrites the bank's payee/amount."""
    from sqlalchemy import select

    from app.db import SessionFactory
    from app.models import (
        LedgerOccurrenceLink,
        LinkStatus,
        OccurrenceStatus,
        RecurringOccurrence,
    )

    acct, series, venmo = await _reconcile_bill_setup(client, "Recon Match Bank")

    # Manual "Match to bill" -> manual proposed link.
    resp = await client.post(
        f"/api/accounts/{acct['id']}/ledger/{venmo['id']}/reconcile/match",
        json={"item_id": series["id"]},
    )
    assert resp.status_code == 200, resp.text
    matched = resp.json()
    rec = matched["reconciliation"]
    assert rec["status"] == "proposed"
    assert rec["source"] == "manual"
    assert rec["series_payee"] == "Rent Co"
    assert rec["kind"] == "bill"
    assert rec["scheduled_amount"] == "1000.00"
    # The ledger keeps the bank's values (bank wins on match).
    assert matched["payee"] == "Withdrawal VENMO"
    assert matched["amount"] == "-30.00"

    # Accept -> the link becomes accepted and the series advances.
    resp = await client.post(
        f"/api/accounts/{acct['id']}/ledger/{venmo['id']}/reconcile/accept"
    )
    assert resp.status_code == 200, resp.text
    accepted = resp.json()
    assert accepted["reconciliation"]["status"] == "accepted"
    assert accepted["payee"] == "Withdrawal VENMO"  # still the bank's payee

    # Series advanced from 08-15 -> 09-15 (monthly); the 08-15 occurrence is entered.
    got = (await client.get(f"/api/recurring/{series['id']}")).json()
    assert got["next_date"] == "2026-09-15"
    assert got["due_date"] == "2026-09-15"

    async with SessionFactory() as session:
        links = (
            (
                await session.execute(
                    select(LedgerOccurrenceLink).where(
                        LedgerOccurrenceLink.ledger_entry_id == venmo["id"]
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(links) == 1
        assert links[0].status == LinkStatus.ACCEPTED
        assert links[0].source.value == "manual"
        occ = await session.get(RecurringOccurrence, links[0].occurrence_id)
        assert occ is not None
        assert occ.status == OccurrenceStatus.ENTERED
        assert occ.ledger_entry_id == venmo["id"]


async def test_reconcile_reject_dont_match_returns_row_to_normal(client) -> None:
    """'Don't match' rejects the proposed link and does NOT advance the series."""
    acct, series, venmo = await _reconcile_bill_setup(client, "Recon Reject Bank")

    await client.post(
        f"/api/accounts/{acct['id']}/ledger/{venmo['id']}/reconcile/match",
        json={"item_id": series["id"]},
    )
    resp = await client.post(
        f"/api/accounts/{acct['id']}/ledger/{venmo['id']}/reconcile/reject"
    )
    assert resp.status_code == 200, resp.text
    rejected = resp.json()
    assert rejected["reconciliation"] is None  # row returns to normal

    # The series did not advance (its 08-15 occurrence is still pending).
    got = (await client.get(f"/api/recurring/{series['id']}")).json()
    assert got["next_date"] == "2026-08-15"
    assert got["due_date"] == "2026-08-15"


async def test_reconcile_auto_proposed_link_accept_matches_real_flow(client) -> None:
    """The full real flow: importing a matching statement auto-proposes a link
    (Phase 5), the ledger surfaces it as reconciliation data, and Accept
    advances the series (Phase 6)."""
    acct = await _create_account(client, "Recon Auto Bank", "checking")
    payee = await _create_payee(client, "First Guild")
    await client.post(
        "/api/recurring",
        json={
            "kind": "deposit",
            "payee_id": payee["id"],
            "account_id": acct["id"],
            "amount": "2043.52",
            "frequency": "once",
            "next_date": "2026-08-14",
        },
    )
    await _commit(client, acct["id"], "bank_verbose.qfx")

    ledger = await _ledger(client, acct["id"])
    first = next(e for e in ledger["entries"] if e["payee"] == "Deposit First Guild")
    assert first["reconciliation"]["status"] == "proposed"
    assert first["reconciliation"]["source"] == "auto"
    assert first["reconciliation"]["kind"] == "deposit"

    resp = await client.post(
        f"/api/accounts/{acct['id']}/ledger/{first['id']}/reconcile/accept"
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["reconciliation"]["status"] == "accepted"
    assert resp.json()["payee"] == "Deposit First Guild"


async def test_reconcile_match_wrong_sign_is_rejected(client) -> None:
    """A positive (deposit) entry cannot be matched to a bill (and vice versa)."""
    acct = await _create_account(client, "Recon Sign Bank", "checking")
    bill_payee = await _create_payee(client, "Bill Co")
    bill = (
        await client.post(
            "/api/recurring",
            json={
                "kind": "bill",
                "payee_id": bill_payee["id"],
                "account_id": acct["id"],
                "amount": "50.00",
                "frequency": "monthly",
                "next_date": "2026-08-15",
            },
        )
    ).json()
    await _commit(client, acct["id"], "bank_verbose.qfx")
    ledger = await _ledger(client, acct["id"])
    # Deposit First Guild is positive; a bill match must fail.
    deposit = next(e for e in ledger["entries"] if e["payee"] == "Deposit First Guild")
    resp = await client.post(
        f"/api/accounts/{acct['id']}/ledger/{deposit['id']}/reconcile/match",
        json={"item_id": bill["id"]},
    )
    assert resp.status_code == 400, resp.text
    assert "only match a deposit" in resp.text


async def test_reconcile_guards(client) -> None:
    """Accept/reject with no link and match to a missing item are handled."""
    acct = await _create_account(client, "Recon Guard Bank", "checking")
    await _commit(client, acct["id"], "bank_verbose.qfx")
    ledger = await _ledger(client, acct["id"])
    venmo = next(e for e in ledger["entries"] if e["payee"] == "Withdrawal VENMO")

    resp = await client.post(
        f"/api/accounts/{acct['id']}/ledger/{venmo['id']}/reconcile/accept"
    )
    assert resp.status_code == 400
    resp = await client.post(
        f"/api/accounts/{acct['id']}/ledger/{venmo['id']}/reconcile/reject"
    )
    assert resp.status_code == 400

    resp = await client.post(
        f"/api/accounts/{acct['id']}/ledger/{venmo['id']}/reconcile/match",
        json={"item_id": 999999},
    )
    assert resp.status_code == 404


# ---- Cash flow forecast (feature #0027 / #0028) ------------------------------


async def test_forecast_projects_bank_accounts_and_transactions(client) -> None:
    checking = await _create_account(client, "Checking", "checking")
    savings = await _create_account(client, "Savings", "savings")
    await _create_account(client, "Card", "credit")  # credit is out of scope

    async def _payee(name: str) -> dict:
        resp = await client.post("/api/payees", json={"name": name})
        assert resp.status_code in (200, 201), resp.text
        return resp.json()

    acme = await _payee("ACME")
    payroll = await _payee("Payroll")

    today = clock.today()
    r1 = await client.post(
        "/api/recurring",
        json={
            "kind": "bill",
            "payee_id": acme["id"],
            "account_id": checking["id"],
            "amount": "100.00",
            "frequency": "monthly",
            "next_date": today.isoformat(),
        },
    )
    assert r1.status_code == 201, r1.text
    r2 = await client.post(
        "/api/recurring",
        json={
            "kind": "deposit",
            "payee_id": payroll["id"],
            "account_id": savings["id"],
            "amount": "50.00",
            "frequency": "weekly",
            "next_date": today.isoformat(),
        },
    )
    assert r2.status_code == 201, r2.text

    span_start = today.isoformat()
    span_end = (today + timedelta(days=60)).isoformat()
    resp = await client.get(
        "/api/forecast", params={"start": span_start, "end": span_end}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["span"]["start"] == span_start
    assert body["span"]["end"] == span_end

    # Bank accounts are the cash-flow scope; the credit card is also surfaced
    # (kind='credit' — a current-day balance, not a projected transaction).
    names = {a["account_name"] for a in body["accounts"]}
    assert names == {"Checking", "Savings", "Card"}
    card = next(a for a in body["accounts"] if a["account_name"] == "Card")
    assert card["kind"] == "credit"
    # The credit card projects no transactions.
    assert all(t["account_id"] != card["account_id"] for t in body["transactions"])
    # Its daily series is flat (no transactions) across the whole span.
    assert len(card["daily"]) == 61

    # Bills project negative, deposits positive.
    bills = [t for t in body["transactions"] if t["kind"] == "bill"]
    deposits = [t for t in body["transactions"] if t["kind"] == "deposit"]
    assert bills and deposits
    assert all(t["amount"].startswith("-") for t in bills)
    assert all(not t["amount"].startswith("-") for t in deposits)
    assert all(span_start <= t["due_date"] <= span_end for t in body["transactions"])

    # Per-account daily series covers every calendar day of the span inclusive.
    checking_series = next(
        a for a in body["accounts"] if a["account_name"] == "Checking"
    )
    assert len(checking_series["daily"]) == 61
    assert checking_series["daily"][0]["date"] == span_start
    assert checking_series["daily"][-1]["date"] == span_end

    # end < start is rejected.
    bad = await client.get(
        "/api/forecast",
        params={"start": span_end, "end": span_start},
    )
    assert bad.status_code == 400


async def test_forecast_projects_overdue_bill_and_future_register_entry(
    client,
) -> None:
    """Issue #0036: an overdue unpaid bill retains its due date but lands today, and a
    future-dated register entry is projected at its date, while the anchor
    balance excludes future-dated entries (no double-count)."""
    checking = await _create_account(client, "Checking", "checking")
    patch = await client.patch(
        f"/api/accounts/{checking['id']}", json={"opening_balance": "1000.00"}
    )
    assert patch.status_code == 200, patch.text

    payee_resp = await client.post("/api/payees", json={"name": "ACME"})
    assert payee_resp.status_code in (200, 201), payee_resp.text
    acme = payee_resp.json()

    today = clock.today()
    overdue = today - timedelta(days=45)
    future = today + timedelta(days=30)

    # An overdue bill: pending occurrence due 45 days ago, never entered.
    r = await client.post(
        "/api/recurring",
        json={
            "kind": "bill",
            "payee_id": acme["id"],
            "account_id": checking["id"],
            "amount": "200.00",
            "frequency": "once",
            "next_date": overdue.isoformat(),
        },
    )
    assert r.status_code == 201, r.text

    # A future-dated manual entry sitting in the register as a ledger row.
    entry = await client.post(
        f"/api/accounts/{checking['id']}/ledger",
        json={"date": future.isoformat(), "amount": "-250.00", "payee": "Future Bill"},
    )
    assert entry.status_code == 201, entry.text

    start = (today - timedelta(days=60)).isoformat()
    end = (today + timedelta(days=60)).isoformat()
    resp = await client.get("/api/forecast", params={"start": start, "end": end})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    series = next(a for a in body["accounts"] if a["account_name"] == "Checking")

    # Anchor excludes the future-dated entry: opening + entries <= today = 1000.
    assert Decimal(series["current_balance"]) == Decimal("1000.00")

    # The overdue bill appears at its due date (not elided past today).
    due_dates = {t["due_date"] for t in body["transactions"] if t["item_id"] > 0}
    assert overdue.isoformat() in due_dates

    # The future-dated register entry appears as a discrete transaction at its
    # date, with a (negated) ledger-entry item id distinct from series ids.
    reg_rows = [t for t in body["transactions"] if t["item_id"] < 0]
    assert len(reg_rows) == 1
    assert reg_rows[0]["due_date"] == future.isoformat()
    assert reg_rows[0]["amount"] == "-250.00"

    # The daily balance steps down today (-200) and again at the
    # future register date (-250), with no double-count of the future entry.
    bal = {p["date"]: Decimal(p["balance"]) for p in series["daily"]}
    assert bal[(overdue - timedelta(days=1)).isoformat()] == Decimal("1000.00")
    assert bal[overdue.isoformat()] == Decimal("1000.00")
    assert bal[(today - timedelta(days=1)).isoformat()] == Decimal("1000.00")
    assert bal[(future - timedelta(days=1)).isoformat()] == Decimal("800.00")
    assert bal[future.isoformat()] == Decimal("550.00")


async def test_forecast_credit_card_two_payoff(client) -> None:
    """AC.6 — a configured credit card (cycle fields + QFX statement balance)
    yields two display-only payoff rows that step its daily series DOWN as a
    cumulative cash outflow (starting at $0, ending at the amount owed)."""
    card = await _create_account(client, "Chase Card", "credit")
    # Default cycle fields (26/24) plus a bank-reported statement balance from
    # the credit QFX import.
    summary = await _commit(client, card["id"], "chase_credit_cycle.qfx")
    assert summary["inserted_count"] == 4

    today = clock.today()
    resp = await client.get(
        "/api/forecast",
        params={
            "start": (today - timedelta(days=30)).isoformat(),
            "end": (today + timedelta(days=120)).isoformat(),
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()

    series = next(a for a in body["accounts"] if a["account_name"] == "Chase Card")
    assert series["kind"] == "credit"
    # The card line starts at $0 (cumulative cash-outflow view).
    assert Decimal(series["current_balance"]) == Decimal("0.00")

    pays = [t for t in body["transactions"] if t["account_id"] == card["id"]]
    # One or two rows depending on where today falls in the cycle — a settled
    # half emits nothing rather than a $0.00 row (issue #0163) — but the amounts
    # always sum to the full owed.
    assert 1 <= len(pays) <= 2
    assert all(t["kind"] == "credit_payment" for t in pays)
    assert all(t["item_id"] < 0 for t in pays)
    assert all(Decimal(t["amount"]) != 0 for t in pays)
    # Payments are cash outflows; -(Payment1 + Payment2) == current_owed.
    assert sum(Decimal(t["amount"]) for t in pays) == Decimal("-3920.50")
    # The card's daily series is non-flat, starts at /near $0, and steps DOWN
    # to the full amount owed at -(Payment1 + Payment2).
    balances = [Decimal(p["balance"]) for p in series["daily"]]
    assert len(set(balances)) > 1
    assert balances[-1] == Decimal("-3920.50")
    assert balances[0] == Decimal("0.00")


# ================= AI Chat (feature #0044) ====================================
# The integration tests below exercise the /api/chat routes against the real
# database. The live model calls are faked (AC.5/AC.9/AC.11): tests
# monkeypatch the module-level seam functions `app.api.chat.build_agent` and
# `app.api.chat.run_agent_response` and the `app.api.chat.settings` keys, so the
# suite is deterministic regardless of the developer's local keys or Codex profile.


class _FakeSettings:
    """The config a chat turn still reads: the sandbox seam and the database.

    The liveness budgets, the routes and the search bound are no longer here — feature #0197 moved them to the settings row, and a
    test pins them with :func:`_store_settings` so it exercises the same path a
    save from the Settings page takes.
    """

    def __init__(
        self,
        *,
        pyvisor_base_url: str = "",
        pyvisor_poll_timeout_seconds: float = 120.0,
    ) -> None:
        self.pyvisor_base_url = pyvisor_base_url
        self.pyvisor_poll_timeout_seconds = pyvisor_poll_timeout_seconds
        # One connection: the agent opens this same database read-only, so
        # "which database may the agent read" is not a question any more (#0304).
        self.database_url = os.environ["MIDINERO_DATABASE_URL"]


async def _store_settings(**values: object) -> None:
    """Persist app-wide settings the way a Settings-page save would (#0198).

    The per-request middleware reloads the snapshot from the settings file
    (#0425), so writing it here is what makes the next request see the value —
    and is a truer fixture than patching an attribute the code no longer reads.
    """
    settings_file.update(runtime_settings.coerce_updates(values))


def _agent_available(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make _require_agent pass by faking a non-None build_agent()."""
    from app.api import chat as chat_api

    monkeypatch.setattr(chat_api, "build_agent", lambda: object())


def _patch_run_canned(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fake run_agent_response to yield one token then done (no network)."""
    from app.api import chat as chat_api

    async def fake_run(*_args, **_kw):
        yield {"type": "token", "text": "Hi"}
        yield {"type": "done", "content": "Hi"}

    monkeypatch.setattr(chat_api, "run_agent_response", fake_run)


async def _new_chat_session(client) -> dict:
    resp = await client.post("/api/chat/sessions", json={"search_enabled": False})
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _drain_stream(client, session_id: int, content: str) -> list[str]:
    """POST a message and fully consume the stream (runs persistence)."""
    async with client.stream(
        "POST", f"/api/chat/sessions/{session_id}/messages", json={"content": content}
    ) as resp:
        assert resp.status_code == 200, resp.text
        return await _sse_frames(resp)


async def _sse_frames(resp):
    """Split an SSE body into its raw ``data: ...`` frames (handling chunking)."""
    buffer = ""
    frames: list[str] = []
    async for chunk in resp.aiter_text():
        buffer += chunk
        while "\n\n" in buffer:
            frame, buffer = buffer.split("\n\n", 1)
            frames.append(frame)
    return frames


async def test_chat_session_crud(client, monkeypatch) -> None:
    """AC.3 — create, list, update, and delete chat sessions persist."""
    _agent_available(monkeypatch)
    resp = await client.post(
        "/api/chat/sessions", json={"title": "First", "search_enabled": True}
    )
    assert resp.status_code == 201, resp.text
    created = resp.json()
    sid = created["id"]
    assert created["search_enabled"] is True

    resp = await client.get("/api/chat/sessions")
    assert resp.status_code == 200
    listed = next(s for s in resp.json() if s["id"] == sid)
    assert listed["message_count"] == 0

    resp = await client.patch(
        f"/api/chat/sessions/{sid}", json={"title": "Renamed", "search_enabled": False}
    )
    assert resp.status_code == 200
    updated = resp.json()
    assert updated["title"] == "Renamed" and updated["search_enabled"] is False

    resp = await client.delete(f"/api/chat/sessions/{sid}")
    assert resp.status_code == 204
    resp = await client.get("/api/chat/sessions")
    assert all(s["id"] != sid for s in resp.json())


async def test_delete_session_soft_deletes_and_retains_data(
    client, monkeypatch
) -> None:
    """AC.3 — deleting a session hides it from the UI but retains its data."""
    _agent_available(monkeypatch)
    _patch_run_canned(monkeypatch)
    session = await _new_chat_session(client)
    sid = session["id"]
    await _drain_stream(client, sid, "hi")

    assert (await client.delete(f"/api/chat/sessions/{sid}")).status_code == 204

    # Read through the mapped columns: a boolean is 0/1 in raw SQLite SQL, and
    # asserting on the raw value would be asserting on the storage (#0303).
    async with SessionFactory() as db:
        archived = await db.scalar(
            select(ChatSession.archived).where(ChatSession.id == sid)
        )
        msg_count = await db.scalar(
            select(func.count())
            .select_from(ChatMessage)
            .where(ChatMessage.session_id == sid)
        )
        sess_count = await db.scalar(
            select(func.count()).select_from(ChatSession).where(ChatSession.id == sid)
        )
    # Soft delete: row kept and flagged, messages retained for training.
    assert archived is True
    assert sess_count == 1
    assert msg_count != 0

    # Hidden from the UI: not listed, and session-scoped reads now 404.
    resp = await client.get("/api/chat/sessions")
    assert all(s["id"] != sid for s in resp.json())
    assert (await client.get(f"/api/chat/sessions/{sid}/messages")).status_code == 404


async def test_multi_turn_history_persisted(client, monkeypatch) -> None:
    """AC.4 — two turns persist in order and build_history replays them."""
    _agent_available(monkeypatch)
    _patch_run_canned(monkeypatch)
    session = await _new_chat_session(client)
    sid = session["id"]
    for msg in ("first", "second"):
        await _drain_stream(client, sid, msg)

    resp = await client.get(f"/api/chat/sessions/{sid}/messages")
    assert resp.status_code == 200
    msgs = resp.json()
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]
    assert msgs[0]["turn_id"] == msgs[1]["turn_id"]
    assert msgs[2]["turn_id"] == msgs[3]["turn_id"]
    assert msgs[0]["turn_id"] != msgs[2]["turn_id"]
    turns = (await client.get(f"/api/chat/sessions/{sid}/turns")).json()
    assert [turn["status"] for turn in turns] == ["completed", "completed"]

    from sqlalchemy import select

    from app.chat_service import build_history
    from app.models import ChatMessage

    async with SessionFactory() as db:
        rows = (
            (
                await db.execute(
                    select(ChatMessage)
                    .where(ChatMessage.session_id == sid)
                    .order_by(ChatMessage.id)
                )
            )
            .scalars()
            .all()
        )
    history = build_history(list(rows))
    assert [h.kind for h in history] == ["request", "response", "request", "response"]


async def test_chat_rejects_second_send_while_turn_active(client, monkeypatch) -> None:
    """#0123 — the durable active turn, not browser state, owns exclusivity."""
    from app import repositories as repo

    _agent_available(monkeypatch)
    sid = (await _new_chat_session(client))["id"]
    async with SessionFactory() as db:
        turn = await repo.create_chat_turn(db, sid)
        assert turn is not None
        await db.commit()

    response = await client.post(
        f"/api/chat/sessions/{sid}/messages", json={"content": "overlap"}
    )
    assert response.status_code == 409


async def test_chat_messages_advance_session_recency(client, monkeypatch) -> None:
    """#0126 — message persistence, and only message persistence, is recency."""
    from sqlalchemy import select, text

    from app.models import ChatSession

    _agent_available(monkeypatch)
    _patch_run_canned(monkeypatch)
    first = await _new_chat_session(client)
    second = await _new_chat_session(client)
    async with SessionFactory() as db:
        await db.execute(
            text("UPDATE chat_sessions SET updated_at = '2000-01-01' WHERE id = :id"),
            {"id": first["id"]},
        )
        await db.commit()
    await _drain_stream(client, first["id"], "make this recent")
    listed = (await client.get("/api/chat/sessions")).json()
    assert next(row for row in listed if row["id"] == first["id"])["message_count"] == 2
    relevant = [row["id"] for row in listed if row["id"] in {first["id"], second["id"]}]
    assert relevant == [first["id"], second["id"]]
    async with SessionFactory() as db:
        refreshed = await db.scalar(
            select(ChatSession).where(ChatSession.id == first["id"])
        )
        assert refreshed is not None
        assert refreshed.updated_at.isoformat().startswith("2000-") is False


async def test_restart_recovery_fails_turn_and_cancels_pending_audits(
    client, monkeypatch
) -> None:
    """#0124 — durable pending work cannot survive loss of its broker."""
    from sqlalchemy import select

    from app import repositories as repo
    from app.models import ChatToolCall, ChatTurn, ChatTurnStatus

    _agent_available(monkeypatch)
    sid = (await _new_chat_session(client))["id"]
    async with SessionFactory() as db:
        turn = await repo.create_chat_turn(db, sid)
        assert turn is not None
        call = await repo.create_chat_tool_call(
            db,
            session_id=sid,
            turn_id=turn.id,
            tool_name="set_labels_batch",
            args={},
            kind="write",
            safety_verdict="allow",
        )
        await db.commit()
        turn_id, call_id = turn.id, call.id
    async with SessionFactory() as db:
        await repo.recover_orphaned_chat_turns(db)
        await db.commit()
    async with SessionFactory() as db:
        recovered = await db.get(ChatTurn, turn_id)
        audit = await db.scalar(select(ChatToolCall).where(ChatToolCall.id == call_id))
        assert recovered is not None and recovered.status == ChatTurnStatus.FAILED
        assert audit is not None and audit.terminal_status == "cancelled"


async def test_send_message_streams_sse(client, monkeypatch) -> None:
    """AC.5 — POST /messages returns token frames then a done frame; the
    assistant message is persisted after the stream completes."""
    _agent_available(monkeypatch)

    async def fake_run(*_args, **_kw):
        yield {"type": "token", "text": "Hel"}
        yield {"type": "token", "text": "lo"}
        yield {"type": "done", "content": "Hello"}

    from app.api import chat as chat_api

    monkeypatch.setattr(chat_api, "run_agent_response", fake_run)

    session = await _new_chat_session(client)
    sid = session["id"]
    async with client.stream(
        "POST", f"/api/chat/sessions/{sid}/messages", json={"content": "hi"}
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        frames = await _sse_frames(resp)

    events = [__import__("json").loads(f[len("data: ") :]) for f in frames]
    assert [e["type"] for e in events] == [
        "turn_started",
        "token",
        "token",
        "done",
    ]
    assert events[0]["turn_id"] > 0
    assert events[1]["text"] == "Hel" and events[2]["text"] == "lo"
    assert events[3]["content"] == "Hello"
    assert events[3]["message_id"] > 0

    resp = await client.get(f"/api/chat/sessions/{sid}/messages")
    assert [m["role"] for m in resp.json()] == ["user", "assistant"]


@pytest.mark.parametrize(
    ("failure", "expected_code"),
    [
        (RuntimeError("upstream failed"), "agent_stream_ended_without_response"),
        (ChatTurnAborted("model_aborted", "Model aborted."), "model_aborted"),
    ],
)
async def test_send_message_persists_agent_stream_failures(
    client, monkeypatch, failure: Exception, expected_code: str
) -> None:
    from app.api import chat as chat_api
    from app.models import ChatTurn, ChatTurnStatus

    _agent_available(monkeypatch)

    async def fake_run(*_args, **_kw):
        if False:
            yield {}
        raise failure

    monkeypatch.setattr(chat_api, "run_agent_response", fake_run)
    sid = (await _new_chat_session(client))["id"]
    frames = await _drain_stream(client, sid, "hi")
    events = [json.loads(frame[len("data: ") :]) for frame in frames]
    assert events[0]["type"] == "turn_started"
    assert [event["type"] for event in events[1:]] == ["error"]

    async with SessionFactory() as db:
        turn = await db.get(ChatTurn, events[0]["turn_id"])
        assert turn is not None
        assert turn.status == ChatTurnStatus.FAILED
        assert turn.error_code == expected_code


async def test_send_message_deadline_emits_terminal_error(client, monkeypatch) -> None:
    from app.api import chat as chat_api

    _agent_available(monkeypatch)
    monkeypatch.setattr(chat_api, "settings", _FakeSettings())
    await _store_settings(chat_turn_timeout_seconds="0.01")

    async def fake_run(*_args, **_kw):
        await asyncio.Event().wait()
        yield {"type": "done", "content": "unreachable"}

    monkeypatch.setattr(chat_api, "run_agent_response", fake_run)
    sid = (await _new_chat_session(client))["id"]
    frames = await _drain_stream(client, sid, "hi")
    events = [json.loads(frame[len("data: ") :]) for frame in frames]
    assert [event["type"] for event in events] == ["turn_started", "error"]
    assert events[1]["error_code"] == "turn_deadline_exceeded"


async def test_a_running_turn_keeps_the_budgets_it_started_with(
    client, monkeypatch
) -> None:
    """Story #0201: a save applies to the next turn, not to one in flight.

    A budget read per *use* rather than per *turn* would let a save move a live
    turn's deadline, which is the one failure mode these settings must not have:
    a turn that dies with nothing pointing back at the setting that killed it.
    """
    from app.api import chat as chat_api

    _agent_available(monkeypatch)
    monkeypatch.setattr(chat_api, "settings", _FakeSettings())

    captured: list[float] = []

    async def fake_run(*args, **_kw):
        # (session, history, content, runtime) — the runtime carries the
        # controller the turn was started with.
        captured.append(args[3].controller.total_timeout_seconds)
        # A save landing mid-turn must not reach the turn already running.
        await _store_settings(chat_turn_timeout_seconds="42")
        yield {"type": "done", "content": "ok"}

    monkeypatch.setattr(chat_api, "run_agent_response", fake_run)
    sid = (await _new_chat_session(client))["id"]

    await _drain_stream(client, sid, "first")
    assert captured == [1800.0]
    # The turn that ran kept 1800; the next one starts on the saved 42.
    await _drain_stream(client, sid, "second")
    assert captured == [1800.0, 42.0]


async def test_retries_are_bounded_by_the_whole_turn_deadline(
    client, monkeypatch
) -> None:
    """The documented relationship survives a change to either setting.

    Provider retries live inside the outer deadline, so raising the retry count
    cannot extend a turn past it — the controller carries both, and the deadline
    is what the turn is raced against.
    """
    from app.api import chat as chat_api

    _agent_available(monkeypatch)
    monkeypatch.setattr(chat_api, "settings", _FakeSettings())
    await _store_settings(chat_model_retries="5", chat_turn_timeout_seconds="0.01")

    async def never_finishes(*_args, **_kw):
        await asyncio.Event().wait()
        yield {"type": "done", "content": "unreachable"}

    monkeypatch.setattr(chat_api, "run_agent_response", never_finishes)
    sid = (await _new_chat_session(client))["id"]
    events = [
        json.loads(frame[len("data: ") :])
        for frame in await _drain_stream(client, sid, "hi")
    ]
    assert events[-1]["error_code"] == "turn_deadline_exceeded"


@pytest.mark.parametrize("terminal_type", ["done", "error"])
async def test_send_message_heartbeats_stop_at_terminal_frame(
    client, monkeypatch, terminal_type
) -> None:
    from app.api import chat as chat_api

    _agent_available(monkeypatch)
    monkeypatch.setattr(chat_api, "settings", _FakeSettings())
    await _store_settings(chat_sse_heartbeat_seconds="0.01")
    heartbeat_seen = asyncio.Event()
    terminal_seen = asyncio.Event()
    original_sse = chat_api._sse

    def observe_frame(frame):
        if frame["type"] == "heartbeat":
            heartbeat_seen.set()
        if frame["type"] == terminal_type:
            terminal_seen.set()
        return original_sse(frame)

    monkeypatch.setattr(chat_api, "_sse", observe_frame)

    async def fake_run(*_args, **_kw):
        await asyncio.wait_for(heartbeat_seen.wait(), timeout=5)
        yield (
            {"type": "done", "content": "ok"}
            if terminal_type == "done"
            else {"type": "error", "detail": "Synthetic failure"}
        )
        # Keep the durable task alive beyond the terminal frame (#0372).
        await asyncio.wait_for(terminal_seen.wait(), timeout=5)
        await asyncio.sleep(0.03)

    monkeypatch.setattr(chat_api, "run_agent_response", fake_run)
    sid = (await _new_chat_session(client))["id"]
    frames = await _drain_stream(client, sid, "hi")
    events = [json.loads(frame[len("data: ") :]) for frame in frames]
    assert events[0]["type"] == "turn_started"
    assert any(event["type"] == "heartbeat" for event in events)
    assert events[-1]["type"] == terminal_type
    assert events[0]["turn_id"] not in chat_api._LIVE_TURNS


async def test_cancel_turn_cancels_live_task_and_is_scoped(client, monkeypatch) -> None:
    from app.api import chat as chat_api
    from app.chat_service import ChatTurnController
    from app.models import ChatTurnStatus

    _agent_available(monkeypatch)
    sid = (await _new_chat_session(client))["id"]
    async with SessionFactory() as db:
        turn = await repo.create_chat_turn(db, sid)
        assert turn is not None
        await db.commit()
        turn_id = turn.id

    task = asyncio.create_task(asyncio.Event().wait())
    controller = ChatTurnController()
    chat_api._LIVE_TURNS[turn_id] = chat_api._LiveTurn(controller, task)
    try:
        resp = await client.post(f"/api/chat/sessions/{sid}/turns/{turn_id}/cancel")
        assert resp.status_code == 200
        assert resp.json()["status"] == ChatTurnStatus.CANCELLED
        assert controller.aborted is not None
        assert controller.aborted.error_code == "user_cancelled"
        with pytest.raises(asyncio.CancelledError):
            await task
        assert (
            await client.post(f"/api/chat/sessions/{sid + 1}/turns/{turn_id}/cancel")
        ).status_code == 404
    finally:
        chat_api._LIVE_TURNS.pop(turn_id, None)


def _patch_run_with_activity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fake run_agent_response to emit two completed tool calls (a read and an
    approved write) interleaved into the outbox, then a normal reply."""
    from app.api import chat as chat_api

    async def fake_run(*_args, **_kw):
        deps = _kw["deps"]
        await deps.emit(
            {"type": "tool_result", "tool": "read_forecast", "kind": "read", "ok": True}
        )
        await deps.emit(
            {
                "type": "tool_result",
                "tool": "create_ledger_entry",
                "kind": "write",
                "ok": True,
                "approved": True,
            }
        )
        yield {"type": "token", "text": "Answer"}
        yield {"type": "done", "content": "Answer"}

    monkeypatch.setattr(chat_api, "run_agent_response", fake_run)


async def test_within_turn_activity_persisted_and_replayed(client, monkeypatch) -> None:
    """#0051 — a turn's tool activity persists on the assistant message and
    build_history replays it into the next turn's context."""
    _agent_available(monkeypatch)
    _patch_run_with_activity(monkeypatch)
    session = await _new_chat_session(client)
    sid = session["id"]
    for msg in ("first", "second"):
        await _drain_stream(client, sid, msg)

    resp = await client.get(f"/api/chat/sessions/{sid}/messages")
    msgs = resp.json()
    assistant_msgs = [m for m in msgs if m["role"] == "assistant"]
    assert len(assistant_msgs) == 2
    expected = [
        {
            "type": "tool_result",
            "tool": "read_forecast",
            "kind": "read",
            "ok": True,
        },
        {
            "type": "tool_result",
            "tool": "create_ledger_entry",
            "kind": "write",
            "ok": True,
            "approved": True,
        },
    ]
    for m in assistant_msgs:
        assert m["activity"] == expected

    from sqlalchemy import select

    from app.chat_service import build_history
    from app.models import ChatMessage

    async with SessionFactory() as db:
        rows = (
            (
                await db.execute(
                    select(ChatMessage)
                    .where(ChatMessage.session_id == sid)
                    .order_by(ChatMessage.id)
                )
            )
            .scalars()
            .all()
        )
    history = build_history(list(rows))
    # The first assistant response carries a recap of what it did (read + approved
    # write), so a second message sees the first turn's actual tool activity.
    first_assistant = history[1].parts[0].content
    assert "1. read_forecast (read) -> ok" in first_assistant
    assert "2. create_ledger_entry (write) -> ok (approved)" in first_assistant


async def test_direct_work_text_and_multiple_tools_reload_in_order(
    client, monkeypatch
) -> None:
    """#0113 — persisted activity reconstructs direct work without polluting
    the terminal assistant content."""
    from app.api import chat as chat_api

    async def fake_run(*_args, **_kw):
        deps = _kw["deps"]
        yield {"type": "subturn_start", "id": "direct-work-1", "title": "Working"}
        yield {
            "type": "token",
            "subturn": "direct-work-1",
            "text": "Checking the ledger and merchant.",
        }
        yield {
            "type": "subturn_result",
            "id": "direct-work-1",
            "title": "Working",
            "summary": "Checking the ledger and merchant.",
            "text": "Checking the ledger and merchant.",
        }
        await deps.emit(
            {
                "type": "tool_result",
                "tool": "query_financial_data",
                "kind": "read",
                "ok": True,
                "args": {"account_id": 7, "limit": 100},
            }
        )
        await deps.emit(
            {
                "type": "tool_result",
                "tool": "web_search",
                "kind": "read",
                "ok": True,
                "args": {"query": "Example Bistro"},
            }
        )
        yield {"type": "token", "text": "Final answer only."}
        yield {"type": "done", "content": "Final answer only."}

    monkeypatch.setattr(chat_api, "run_agent_response", fake_run)
    _agent_available(monkeypatch)
    sid = (await _new_chat_session(client))["id"]
    await _drain_stream(client, sid, "classify dinner")

    messages = (await client.get(f"/api/chat/sessions/{sid}/messages")).json()
    assistant = [message for message in messages if message["role"] == "assistant"][0]
    assert assistant["content"] == "Final answer only."
    assert assistant["activity"] == [
        {
            "type": "subturn",
            "title": "Working",
            "summary": "Checking the ledger and merchant.",
            "text": "Checking the ledger and merchant.",
        },
        {
            "type": "tool_result",
            "tool": "query_financial_data",
            "kind": "read",
            "ok": True,
            "args": {"account_id": 7, "limit": 100},
        },
        {
            "type": "tool_result",
            "tool": "web_search",
            "kind": "read",
            "ok": True,
            "args": {"query": "Example Bistro"},
        },
    ]


async def test_chat_writes_require_a_model_but_stored_history_does_not(
    client, monkeypatch
) -> None:
    """Stored reports/history remain reachable before model sign-in (#0382)."""
    from app import repositories as repo
    from app.api import chat as chat_api
    from app.models import ChatRole, ChatTurnStatus

    monkeypatch.setattr(chat_api, "build_agent", lambda: None)
    async with SessionFactory() as db:
        stored = await repo.create_chat_session(
            db, title="Synthetic stored report", search_enabled=False
        )
        turn = await repo.create_chat_turn(db, stored.id)
        assert turn is not None
        turn.status = ChatTurnStatus.COMPLETED
        await repo.add_chat_message(
            db,
            session_id=stored.id,
            turn_id=turn.id,
            role=ChatRole.ASSISTANT,
            content="Synthetic stored result",
        )
        await db.commit()
        sid, turn_id = stored.id, turn.id
    listed = await client.get("/api/chat/sessions")
    assert listed.status_code == 200
    assert [(row["id"], row["message_count"]) for row in listed.json()] == [(sid, 1)]
    messages = await client.get(f"/api/chat/sessions/{sid}/messages")
    assert (
        messages.status_code == 200
        and messages.json()[0]["content"] == "Synthetic stored result"
    )
    turns = await client.get(f"/api/chat/sessions/{sid}/turns")
    assert turns.status_code == 200 and turns.json()[0]["id"] == turn_id
    assert (await client.get("/api/chat/sessions/999/messages")).status_code == 404
    assert (await client.post("/api/chat/sessions", json={})).status_code == 503
    assert (await client.patch(f"/api/chat/sessions/{sid}", json={})).status_code == 503
    assert (await client.delete(f"/api/chat/sessions/{sid}")).status_code == 503
    response = await client.post(
        f"/api/chat/sessions/{sid}/messages", json={"content": "hi"}
    )
    assert response.status_code == 503 and "codex login" in response.text


async def test_no_keys_ever_appear_in_responses(client, monkeypatch) -> None:
    """AC.8 — no credential appears in any /api/chat response body."""
    from app.api import chat as chat_api

    _agent_available(monkeypatch)
    configure_codex(monkeypatch)
    monkeypatch.setattr(chat_api, "settings", _FakeSettings())

    async def fake_run(*_args, **_kw):
        yield {"type": "token", "text": "ok"}
        yield {"type": "done", "content": "ok"}

    monkeypatch.setattr(chat_api, "run_agent_response", fake_run)

    bodies: list[str] = []
    resp = await client.post("/api/chat/sessions", json={"search_enabled": True})
    bodies.append(resp.text)
    sid = resp.json()["id"]
    bodies.append((await client.get("/api/chat/sessions")).text)
    bodies.append(
        (
            await client.patch(
                f"/api/chat/sessions/{sid}", json={"search_enabled": True}
            )
        ).text
    )
    bodies.append((await client.get(f"/api/chat/sessions/{sid}/messages")).text)

    async with client.stream(
        "POST", f"/api/chat/sessions/{sid}/messages", json={"content": "hi"}
    ) as resp:
        buf = ""
        async for chunk in resp.aiter_text():
            buf += chunk
    bodies.append(buf)

    all_text = "\n".join(bodies)
    assert CODEX_TEST_KEY not in all_text


async def test_update_session_search_enabled(client, monkeypatch) -> None:
    """AC.10 — PATCH /sessions/{id} persists search_enabled and reads back."""
    _agent_available(monkeypatch)
    session = await _new_chat_session(client)
    sid = session["id"]
    assert session["search_enabled"] is False

    resp = await client.patch(
        f"/api/chat/sessions/{sid}", json={"search_enabled": True}
    )
    assert resp.status_code == 200
    assert resp.json()["search_enabled"] is True

    resp = await client.get("/api/chat/sessions")
    got = next(s for s in resp.json() if s["id"] == sid)
    assert got["search_enabled"] is True


async def test_chat_session_toggles_default_enabled(client, monkeypatch) -> None:
    _agent_available(monkeypatch)
    resp = await client.post("/api/chat/sessions", json={})
    assert resp.status_code == 201, resp.text
    assert resp.json()["search_enabled"] is True
    assert resp.json()["tools_enabled"] is True


async def test_search_on_a_provider_without_it_is_reported_not_refused(
    client, monkeypatch, tmp_path
) -> None:
    """A Chat Completions provider has no hosted search: the session says why,
    and a turn with the toggle on still runs (#0329)."""
    from app.api import chat as chat_api

    _agent_available(monkeypatch)
    (tmp_path / "config.toml").write_text(
        'model = "local"\nmodel_provider = "oss"\n', encoding="utf-8"
    )
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))

    async def fake_run(*_args, **_kw):
        yield {"type": "token", "text": "ok"}
        yield {"type": "done", "content": "ok"}

    monkeypatch.setattr(chat_api, "run_agent_response", fake_run)
    resp = await client.post("/api/chat/sessions", json={"search_enabled": True})
    assert resp.status_code == 201, resp.text
    session = resp.json()
    assert session["search_available"] is False
    assert "Chat Completions" in session["search_unavailable_reason"]

    async with client.stream(
        "POST", f"/api/chat/sessions/{session['id']}/messages", json={"content": "q"}
    ) as streamed:
        assert streamed.status_code == 200
        body = "".join([chunk async for chunk in streamed.aiter_text()])
    assert '"type": "done"' in body


async def test_a_responses_provider_reports_search_available(
    client, monkeypatch
) -> None:
    _agent_available(monkeypatch)
    configure_codex(monkeypatch)
    resp = await client.post("/api/chat/sessions", json={"search_enabled": True})
    assert resp.json()["search_available"] is True
    assert resp.json()["search_unavailable_reason"] is None


# ---- ledger search (feature #0069) ------------------------------------------


async def _post_manual(
    client, account_id: int, date: str, amount: str, payee: str, *, kind="manual"
) -> dict:
    resp = await client.post(
        f"/api/accounts/{account_id}/ledger",
        json={"date": date, "amount": amount, "payee": payee, "kind": kind},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _search(client, **params) -> dict:
    resp = await client.get("/api/ledger/search", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_ledger_search_text_filters_and_totals(client) -> None:
    acc_a = await _create_account(client, "Acc-A", "checking")
    acc_b = await _create_account(client, "Acc-B", "checking")

    await _post_manual(client, acc_a["id"], "2026-08-01", "-5.00", "Starbucks Coffee")
    await _post_manual(
        client, acc_a["id"], "2026-08-10", "20.00", "Paycheck", kind="deposit"
    )
    await _post_manual(
        client, acc_b["id"], "2026-08-15", "-120.00", "AT&T Bill", kind="withdrawal"
    )

    # Free-text matches payee substring, case-insensitively, across accounts.
    out = await _search(client, q="coffee")
    assert out["total_matches"] == 1
    assert out["total_sum"] == "-5.00"
    (match,) = out["entries"]
    assert match["payee"] == "Starbucks Coffee"
    assert match["account_name"] == "Acc-A"
    assert match["account_id"] == acc_a["id"]
    # Search results carry no running balance.
    assert "running_balance" not in match

    # Cross-account total over everything.
    out = await _search(client)
    assert out["total_matches"] == 3
    assert out["total_sum"] == "-105.00"

    # Account filter narrows to one account only.
    out = await _search(client, account_id=acc_b["id"])
    assert out["total_matches"] == 1
    assert out["entries"][0]["payee"] == "AT&T Bill"

    # Date range is inclusive.
    out = await _search(client, date_from="2026-08-10")
    assert {e["payee"] for e in out["entries"]} == {"Paycheck", "AT&T Bill"}

    # Signed-amount range.
    out = await _search(client, amount_min="-10", amount_max="-1")
    assert [e["payee"] for e in out["entries"]] == ["Starbucks Coffee"]

    # Kind filter.
    out = await _search(client, kind="deposit")
    assert [e["payee"] for e in out["entries"]] == ["Paycheck"]


# ---- issue #0160: QFX reconciliation keeps a manual transfer's identity -------


async def _transfer_accounts(client) -> tuple[dict, dict, dict]:
    """A checking → savings manual transfer of $450.00, plus its two accounts."""
    checking = await _create_account(client, "Xfer Checking", "checking")
    savings = await _create_account(client, "Xfer Savings", "savings")
    resp = await client.post(
        f"/api/accounts/{checking['id']}/ledger",
        json={
            "date": "2026-08-12",
            "amount": "450.00",
            "payee": "Credit Card Payment",
            "kind": "transfer",
            "to_account_id": savings["id"],
        },
    )
    assert resp.status_code == 201, resp.text
    return checking, savings, resp.json()


async def _accept_manual_match(client, account_id: int, payee: str) -> dict:
    """Accept the proposed manual-entry match on the account's imported row."""
    page = await _ledger(client, account_id)
    imported = next(
        e for e in page["entries"] if e["source"] == "imported" and e["payee"] == payee
    )
    assert imported["manual_match"]["status"] == "proposed", imported["manual_match"]
    resp = await client.post(
        f"/api/accounts/{account_id}/ledger/{imported['id']}/reconcile/manual-accept"
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_transfer_reconcile_one_leg_keeps_the_pair(client) -> None:
    """Issue #0160: accepting the QFX match for one leg substitutes the imported
    row into the transfer instead of cascading the link away — the manual
    counterpart stays linked, and nothing is double-counted."""
    from sqlalchemy import select

    from app.db import SessionFactory
    from app.models import LedgerEntry, Transfer

    checking, savings, created = await _transfer_accounts(client)
    transfer_id = created["transfer"]["id"]
    manual_to_id = created["transfer"]["to_entry_id"]

    await _commit(client, checking["id"], "transfer_from.qfx")
    accepted = await _accept_manual_match(client, checking["id"], "Credit Card Payment")

    # The imported row is now the From leg and is classified as a transfer.
    assert accepted["kind"] == "transfer"
    assert accepted["transfer"]["id"] == transfer_id
    assert accepted["transfer"]["from_entry_id"] == accepted["id"]
    assert accepted["transfer"]["to_entry_id"] == manual_to_id

    async with SessionFactory() as session:
        transfer = await session.get(Transfer, transfer_id)
        assert transfer is not None
        assert transfer.from_entry_id == accepted["id"]
        assert transfer.to_entry_id == manual_to_id
        # No duplicate: the manual From leg is gone, one row per account.
        rows = (
            (
                await session.execute(
                    select(LedgerEntry).order_by(LedgerEntry.account_id)
                )
            )
            .scalars()
            .all()
        )
        assert [(r.account_id, str(r.amount)) for r in rows] == [
            (checking["id"], "-450.00"),
            (savings["id"], "450.00"),
        ]
        assert all(r.kind == EntryKind.TRANSFER for r in rows)

    # The surviving manual counterpart is still usable and still paired:
    # deleting either side takes both legs (issue #0037 semantics preserved).
    resp = await client.delete(f"/api/accounts/{savings['id']}/ledger/{manual_to_id}")
    assert resp.status_code in (200, 204), resp.text
    async with SessionFactory() as session:
        assert (await session.execute(select(LedgerEntry))).scalars().all() == []
        assert (await session.execute(select(Transfer))).scalars().all() == []


async def test_transfer_reconcile_both_legs_links_the_imported_rows(client) -> None:
    """Both sides imported and accepted: the two authoritative QFX rows end up
    linked as one transfer, netting to zero and out of Spending by label."""
    from sqlalchemy import select

    from app.db import SessionFactory
    from app.models import LedgerEntry, Transfer

    checking, savings, created = await _transfer_accounts(client)
    transfer_id = created["transfer"]["id"]

    await _commit(client, checking["id"], "transfer_from.qfx")
    from_leg = await _accept_manual_match(client, checking["id"], "Credit Card Payment")
    await _commit(client, savings["id"], "transfer_to.qfx")
    to_leg = await _accept_manual_match(client, savings["id"], "Credit Card Payment")

    assert to_leg["kind"] == "transfer"
    assert to_leg["transfer"]["id"] == transfer_id
    assert to_leg["transfer"]["from_entry_id"] == from_leg["id"]
    assert to_leg["transfer"]["to_entry_id"] == to_leg["id"]

    async with SessionFactory() as session:
        rows = (await session.execute(select(LedgerEntry))).scalars().all()
        assert len(rows) == 2
        assert {r.id for r in rows} == {from_leg["id"], to_leg["id"]}
        assert all(r.source.value == "imported" for r in rows)
        assert all(r.kind == EntryKind.TRANSFER for r in rows)
        assert sum(r.amount for r in rows) == Decimal("0.00")
        transfers = (await session.execute(select(Transfer))).scalars().all()
        assert len(transfers) == 1
        assert (transfers[0].from_entry_id, transfers[0].to_entry_id) == (
            from_leg["id"],
            to_leg["id"],
        )

    # Actual spending ignores the pair: an internal move is not spending.
    label = (
        await client.post("/api/labels", json={"name": "Credit Card Payment"})
    ).json()
    async with SessionFactory() as session:
        await repo.set_entry_label(session, from_leg["id"], label["id"])
        await session.commit()

    report = await client.get(
        "/api/budget",
        params={"start": "2026-01-01", "end": "2026-12-31"},
    )
    assert report.status_code == 200, report.text
    assert report.json()["outflows"]["actual"] == "0.00"
    assert report.json()["inflows"]["actual"] == "0.00"


async def test_transfer_reconcile_to_leg_first_still_links_both(client) -> None:
    """The same holds in the other import order: To leg accepted first."""
    from sqlalchemy import select

    from app.db import SessionFactory
    from app.models import Transfer

    checking, savings, created = await _transfer_accounts(client)
    transfer_id = created["transfer"]["id"]

    await _commit(client, savings["id"], "transfer_to.qfx")
    to_leg = await _accept_manual_match(client, savings["id"], "Credit Card Payment")
    assert to_leg["transfer"]["id"] == transfer_id
    assert to_leg["transfer"]["to_entry_id"] == to_leg["id"]

    await _commit(client, checking["id"], "transfer_from.qfx")
    from_leg = await _accept_manual_match(client, checking["id"], "Credit Card Payment")

    async with SessionFactory() as session:
        transfers = (await session.execute(select(Transfer))).scalars().all()
        assert len(transfers) == 1
        assert (transfers[0].from_entry_id, transfers[0].to_entry_id) == (
            from_leg["id"],
            to_leg["id"],
        )


async def test_forecast_scheduled_transfer_pays_card_without_double_counting(
    client,
) -> None:
    """Issue #0163: a future-dated transfer that pays a configured card off must
    move the money exactly once. The bank leg dips the checking line on the
    transfer date and the card projects no synthetic payoff — before the fix the
    card still dipped the full amount again on its payment-due day."""
    checking = await _create_account(client, "Xfer Checking", "checking")
    card = await _create_account(client, "Chase Card", "credit")
    summary = await _commit(client, card["id"], "chase_credit_cycle.qfx")
    assert summary["inserted_count"] == 4

    today = clock.today()
    pay_date = today + timedelta(days=4)
    owed = Decimal("3920.50")
    resp = await client.post(
        f"/api/accounts/{checking['id']}/ledger",
        json={
            "date": pay_date.isoformat(),
            "amount": str(owed),
            "payee": "Card payoff",
            "kind": "transfer",
            "to_account_id": card["id"],
        },
    )
    assert resp.status_code == 201, resp.text

    body = (
        await client.get(
            "/api/forecast",
            params={
                "start": (today - timedelta(days=30)).isoformat(),
                "end": (today + timedelta(days=120)).isoformat(),
            },
        )
    ).json()

    # The card projects nothing: the payment the user scheduled is the payoff.
    assert [t for t in body["transactions"] if t["account_id"] == card["id"]] == []
    card_series = next(a for a in body["accounts"] if a["account_id"] == card["id"])
    assert {Decimal(p["balance"]) for p in card_series["daily"]} == {Decimal("0.00")}

    # The bank side moves the money once, on the transfer's date.
    bank_rows = [t for t in body["transactions"] if t["account_id"] == checking["id"]]
    assert [(t["due_date"], t["amount"]) for t in bank_rows] == [
        (pay_date.isoformat(), f"-{owed}")
    ]
    bank_series = next(a for a in body["accounts"] if a["account_id"] == checking["id"])
    bal = {p["date"]: Decimal(p["balance"]) for p in bank_series["daily"]}
    assert bal[(pay_date - timedelta(days=1)).isoformat()] == Decimal("0.00")
    assert bal[pay_date.isoformat()] == -owed
    assert bal[(today + timedelta(days=120)).isoformat()] == -owed


async def test_forecast_partial_scheduled_payment_keeps_the_remainder(client) -> None:
    """A scheduled payment smaller than the balance nets out only its own amount:
    the card still projects the rest (issue #0163)."""
    checking = await _create_account(client, "Xfer Checking", "checking")
    card = await _create_account(client, "Chase Card", "credit")
    await _commit(client, card["id"], "chase_credit_cycle.qfx")

    today = clock.today()
    resp = await client.post(
        f"/api/accounts/{checking['id']}/ledger",
        json={
            "date": (today + timedelta(days=4)).isoformat(),
            "amount": "920.50",
            "payee": "Partial card payment",
            "kind": "transfer",
            "to_account_id": card["id"],
        },
    )
    assert resp.status_code == 201, resp.text

    body = (
        await client.get(
            "/api/forecast",
            params={
                "start": (today - timedelta(days=30)).isoformat(),
                "end": (today + timedelta(days=120)).isoformat(),
            },
        )
    ).json()

    pays = [t for t in body["transactions"] if t["account_id"] == card["id"]]
    assert all(t["kind"] == "credit_payment" for t in pays)
    # 3920.50 owed less the 920.50 already scheduled.
    assert sum(Decimal(t["amount"]) for t in pays) == Decimal("-3000.00")
    card_series = next(a for a in body["accounts"] if a["account_id"] == card["id"])
    assert Decimal(card_series["daily"][-1]["balance"]) == Decimal("-3000.00")


@pytest.mark.parametrize(
    ("amounts", "expected_payoffs"),
    [
        (("100.00", "200.00"), [("2026-02-24", "-500.00"), ("2026-03-24", "-600.00")]),
        (("300.00", "500.00"), [("2026-03-24", "-600.00")]),
        (("500.00", "500.00"), [("2026-03-24", "-400.00")]),
    ],
)
async def test_forecast_two_transfers_reduce_current_statement_first(
    client, monkeypatch, amounts, expected_payoffs
) -> None:
    """Scheduled transfers preserve the following statement's due date (#0393)."""
    today = date(2026, 2, 10)
    monkeypatch.setattr(clock, "today", lambda: today)
    banks = [
        await _create_account(client, "First Checking", "checking"),
        await _create_account(client, "Second Checking", "checking"),
    ]
    async with SessionFactory() as session:
        card = await repo.create_account(
            session,
            name="Statement Allocation Card",
            kind="credit",
            institution_name=None,
            opening_balance=Decimal("-800.00"),
            statement_close_day=26,
            payment_due_day=24,
        )
        card.statement_balance = Decimal("-1400.00")
        card.statement_balance_asof = today
        await repo.create_ledger_entry(
            session,
            account_id=card.id,
            entry_date=date(2026, 2, 1),
            amount=Decimal("-600.00"),
            payee="New cycle purchase",
            memo=None,
            check_num=None,
        )
        await session.commit()
        card_id = card.id

    params = {"start": today.isoformat(), "end": "2026-03-31"}
    before = await client.get("/api/forecast", params=params)
    assert before.status_code == 200, before.text
    assert [
        (t["due_date"], t["amount"])
        for t in before.json()["transactions"]
        if t["account_id"] == card_id
    ] == [("2026-02-24", "-800.00"), ("2026-03-24", "-600.00")]

    for bank, amount in zip(banks, amounts, strict=True):
        response = await client.post(
            f"/api/accounts/{bank['id']}/ledger",
            json={
                "date": "2026-02-11",
                "amount": amount,
                "payee": "Statement payment",
                "kind": "transfer",
                "to_account_id": card_id,
            },
        )
        assert response.status_code == 201, response.text

    response = await client.get("/api/forecast", params=params)
    assert response.status_code == 200, response.text
    body = response.json()
    card_rows = [t for t in body["transactions"] if t["account_id"] == card_id]
    assert all(t["kind"] == "credit_payment" for t in card_rows)
    assert [(t["due_date"], t["amount"]) for t in card_rows] == expected_payoffs
    card_series = next(a for a in body["accounts"] if a["account_id"] == card_id)
    balances = {p["date"]: Decimal(p["balance"]) for p in card_series["daily"]}
    assert balances["2026-02-23"] == 0
    first_payoff = sum(
        Decimal(amount) for due, amount in expected_payoffs if due == "2026-02-24"
    )
    assert balances["2026-02-24"] == first_payoff
    assert balances["2026-03-23"] == first_payoff
    assert balances["2026-03-24"] == sum(Decimal(a) for _, a in expected_payoffs)
    for bank, amount in zip(banks, amounts, strict=True):
        assert [
            (t["due_date"], t["amount"])
            for t in body["transactions"]
            if t["account_id"] == bank["id"]
        ] == [("2026-02-11", f"-{amount}")]


# ---- issue #0235: accepting a match to an entered bill keeps the occurrence ---


async def test_accept_moves_an_entered_bill_onto_the_imported_row(client) -> None:
    """Issue #0235: when the manual row a bill was entered from is matched by a
    QFX import, Accept substitutes the bank's row into the occurrence instead of
    failing on the ``recurring_occurrences`` foreign key."""
    from sqlalchemy import select

    from app.db import SessionFactory
    from app.models import (
        LedgerEntry,
        LedgerOccurrenceLink,
        LinkStatus,
        OccurrenceStatus,
        RecurringOccurrence,
    )

    acct = await _create_account(client, "Bill Match", "checking")
    payee = await _create_payee(client, "Withdrawal VENMO")
    series = (
        await client.post(
            "/api/recurring",
            json={
                "kind": "bill",
                "payee_id": payee["id"],
                "account_id": acct["id"],
                "amount": "30.00",
                "frequency": "monthly",
                "next_date": "2026-08-10",
            },
        )
    ).json()

    # Paid from the register: a manual -30.00 row, an entered occurrence, and an
    # accepted occurrence link all pointing at that row.
    entered = await client.post(
        f"/api/recurring/{series['id']}/enter",
        json={
            "account_id": acct["id"],
            "date": "2026-08-10",
            "amount": "30.00",
            "payee_id": payee["id"],
        },
    )
    assert entered.status_code == 200, entered.text

    # The bank's own export of the same money.
    await _commit(client, acct["id"], "bank_verbose.qfx")
    page = await _ledger(client, acct["id"])
    imported = next(
        e
        for e in page["entries"]
        if e["source"] == "imported" and e["payee"] == "Withdrawal VENMO"
    )
    assert imported["manual_match"]["status"] == "proposed"

    resp = await client.post(
        f"/api/accounts/{acct['id']}/ledger/{imported['id']}/reconcile/manual-accept"
    )
    assert resp.status_code == 200, resp.text

    async with SessionFactory() as session:
        occurrence = (
            (
                await session.execute(
                    select(RecurringOccurrence).where(
                        RecurringOccurrence.item_id == series["id"],
                        RecurringOccurrence.status == OccurrenceStatus.ENTERED.value,
                    )
                )
            )
            .scalars()
            .one()
        )
        # The bill is still recorded, now against the bank's row.
        assert occurrence.ledger_entry_id == imported["id"]
        occ_link = (
            (
                await session.execute(
                    select(LedgerOccurrenceLink).where(
                        LedgerOccurrenceLink.occurrence_id == occurrence.id,
                        LedgerOccurrenceLink.status == LinkStatus.ACCEPTED.value,
                    )
                )
            )
            .scalars()
            .one()
        )
        assert occ_link.ledger_entry_id == imported["id"]
        # The manual copy is gone: the money is counted once.
        manual_rows = (
            (
                await session.execute(
                    select(LedgerEntry).where(
                        LedgerEntry.account_id == acct["id"],
                        LedgerEntry.source == "manual",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert manual_rows == []


async def test_forecast_stops_a_finite_series_after_its_remaining_count(
    client,
) -> None:
    """A series with three occurrences left projects three, through the API and
    through the agent's forecast relation alike (#0324)."""
    today = clock.today()
    start, end = today, today + timedelta(days=365)
    async with SessionFactory() as session:
        account = await repo.create_account(
            session,
            name="Finite series checking",
            kind="checking",
            institution_name=None,
            opening_balance=Decimal("1000.00"),
        )
        payee = await repo.create_payee(session, "Loan servicer")
        await services.create_recurring(
            session,
            kind="bill",
            payee_id=payee.id,
            account_id=account.id,
            amount="100.00",
            frequency="monthly",
            next_date=today + timedelta(days=1),
            remaining_count=3,
            memo=None,
        )
        await session.commit()

    resp = await client.get(
        "/api/forecast", params={"start": start.isoformat(), "end": end.isoformat()}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    loan = [t for t in body["transactions"] if t["payee"] == "Loan servicer"]
    assert len(loan) == 3
    checking = next(a for a in body["accounts"] if a["account_id"] == account.id)
    assert checking["daily"][-1]["balance"] == "700.00"

    rows = await _agent_forecast(start, end, account.id)
    assert len([row for row in rows if row["record_type"] == "transaction"]) == 3


async def test_hosted_citations_reach_the_done_frame_and_stored_message(
    client, monkeypatch
) -> None:
    import fake_responses
    from test_web_search import _provider

    from app import llm

    citation = {
        "url": "https://docs.python.org/3/library/decimal.html",
        "title": "Decimal documentation",
        "start_index": 0,
        "end_index": 12,
    }
    message = fake_responses.message("Decimal docs")
    message["content"][0]["annotations"] = [{"type": "url_citation", **citation}]
    model = llm.model_for(
        _provider(),
        "m",
        transport=fake_responses.transport(
            [fake_responses.search_call("python decimal"), message]
        ),
    )
    monkeypatch.setattr(llm, "build_model", lambda *_args, **_kwargs: model)
    response = await client.post(
        "/api/chat/sessions", json={"search_enabled": True, "tools_enabled": True}
    )
    assert response.status_code == 201
    session = response.json()
    frames = [
        json.loads(frame.removeprefix("data: "))
        for frame in await _drain_stream(
            client, session["id"], "Find official Python decimal documentation."
        )
    ]
    assert any(frame["type"] == "done" for frame in frames), frames
    done = next(frame for frame in frames if frame["type"] == "done")
    assert done["web_citations"] == [citation]
    stored = (await client.get(f"/api/chat/sessions/{session['id']}/messages")).json()
    assert stored[-1]["web_citations"] == [citation]
    assert stored[-1]["content"] == "Decimal docs"


async def test_provider_interruption_saves_results_and_failure_in_chat_history(
    client, monkeypatch
) -> None:
    import httpx2

    from app import chat_service
    from app.agent_tools import audited_runtime_read
    from app.models import ChatRole, ChatTurn, ChatTurnStatus

    _agent_available(monkeypatch)
    monkeypatch.setattr(
        chat_service, "_invoke_agent_factory", lambda *_args, **_kwargs: object()
    )
    attempts = 0

    async def interrupted(_agent, _prompt, _history, deps, _controller):
        nonlocal attempts
        attempts += 1

        async def read(_session):
            return '{"columns":["quarter","spending"],"rows":[["2026-Q1","123.45"]],"complete":true}'

        await audited_runtime_read(
            deps,
            tool="query_financial_data",
            args={"sql": "SELECT '2026-Q1' AS quarter, '123.45' AS spending"},
            load=read,
        )
        yield False, "This incomplete model claim must disappear"
        raise httpx2.RemoteProtocolError("incomplete chunked read")

    monkeypatch.setattr(chat_service, "_stream_tokens", interrupted)
    sid = (await _new_chat_session(client))["id"]
    frames = await _drain_stream(client, sid, "Quarter one spending?")
    events = [json.loads(frame[len("data: ") :]) for frame in frames]
    assert attempts == 1
    done = events[-1]
    assert done["type"] == "done"
    assert done["recovery"]["exception_type"] == "RemoteProtocolError"
    assert "123.45" in done["content"] and "may be incomplete" in done["content"]
    assert "incomplete model claim" not in done["content"]
    assert not any(event["type"] == "error" for event in events)
    messages = (await client.get(f"/api/chat/sessions/{sid}/messages")).json()
    saved = messages[-1]
    assert saved["id"] == done["message_id"]
    assert saved["content"] == done["content"]
    assert saved["activity"][-1] == {"type": "provider_failure", **done["recovery"]}
    assert any(
        entry.get("tool") == "query_financial_data" for entry in saved["activity"]
    )
    async with SessionFactory() as db:
        turn = await db.get(ChatTurn, events[0]["turn_id"])
        assert turn is not None and turn.status == ChatTurnStatus.COMPLETED
    row = ChatMessage(
        role=ChatRole.ASSISTANT, content=saved["content"], activity=saved["activity"]
    )
    history = chat_service.build_history([row])
    assert (
        "Provider interrupted; completed results saved" in history[0].parts[0].content
    )


async def test_label_replacement_clearing_and_omission_preserve_the_financial_row(
    client,
) -> None:
    account = await _create_account(client, "Budget checking", "checking")
    tag_ids = []
    for name in ("Ordinary A", "Ordinary B", "Budget only"):
        response = await client.post("/api/labels", json={"name": name})
        assert response.status_code == 201
        tag_ids.append(response.json()["id"])
    url = f"/api/accounts/{account['id']}/ledger"
    created = await client.post(
        url,
        json={
            "date": "2026-10-01",
            "amount": "12.34",
            "kind": "withdrawal",
            "payee": "Synthetic merchant",
            "label_id": tag_ids[0],
        },
    )
    assert created.status_code == 201, created.text
    entry_id = created.json()["id"]
    for category_id in (tag_ids[1], None, tag_ids[2]):
        response = await client.patch(
            f"{url}/{entry_id}", json={"label_id": category_id}
        )
        assert response.status_code == 200, response.text
        assert response.json()["label_id"] == category_id
        expected_label = response.json()["label"]
        assert (expected_label["id"] if expected_label else None) == category_id
        assert response.json()["amount"] == "-12.34"
    # Omitting the label preserves it.
    edited = await client.patch(f"{url}/{entry_id}", json={"memo": "kept allocation"})
    assert edited.json()["label_id"] == tag_ids[2]
    invalid = await client.patch(
        f"{url}/{entry_id}", json={"label_id": 999999, "amount": "999"}
    )
    assert invalid.status_code == 404
    async with SessionFactory() as db:
        entry = await repo.get_ledger_entry(db, entry_id)
        assert entry is not None and entry.amount == Decimal("-12.34")
    assert (await client.delete(f"/api/labels/{tag_ids[2]}")).status_code == 409
    await client.patch(f"{url}/{entry_id}", json={"label_id": None})
    assert (await client.delete(f"/api/labels/{tag_ids[2]}")).status_code == 204
    page = (await client.get(url)).json()
    assert page["entries"][0]["label_id"] is None
    assert page["entries"][0]["label"] is None


async def test_label_scope_series_enter_and_transfer_rules(client) -> None:
    account = await _create_account(client, "Plan checking", "checking")
    category = (await client.post("/api/labels", json={"name": "Utilities"})).json()
    payee = (
        await client.post("/api/payees", json={"name": "Synthetic utility"})
    ).json()
    created = await client.post(
        "/api/recurring",
        json={
            "kind": "bill",
            "payee_id": payee["id"],
            "account_id": account["id"],
            "amount": "25.00",
            "frequency": "monthly",
            "next_date": "2026-10-20",
            "label_id": category["id"],
        },
    )
    assert created.status_code == 201, created.text
    item_id = created.json()["id"]
    # Entering copies the series classification; clearing the series preserves history.
    entered = await client.post(
        f"/api/recurring/{item_id}/enter",
        json={
            "account_id": account["id"],
            "date": "2026-10-20",
            "amount": "25.00",
            "payee_id": payee["id"],
        },
    )
    assert entered.status_code == 200, entered.text
    ledger = (await client.get(f"/api/accounts/{account['id']}/ledger")).json()[
        "entries"
    ]
    assert ledger[0]["label_id"] == category["id"]
    assert ledger[0]["label"]["id"] == category["id"]
    cleared = await client.patch(f"/api/recurring/{item_id}", json={"label_id": None})
    assert cleared.status_code == 200 and cleared.json()["label_id"] is None
    assert cleared.json()["label"] is None
    history = (await client.get(f"/api/accounts/{account['id']}/ledger")).json()[
        "entries"
    ]
    assert history[0]["label_id"] == category["id"]
    other = await _create_account(client, "Plan savings", "savings")
    url = f"/api/accounts/{account['id']}/ledger"
    transfer = {
        "date": "2026-10-20",
        "amount": "25",
        "kind": "transfer",
        "to_account_id": other["id"],
    }
    labelled = await client.post(url, json={**transfer, "label_id": category["id"]})
    assert labelled.status_code == 201, labelled.text
    assert labelled.json()["label_id"] == category["id"]
    response = await client.post(url, json=transfer)
    assert response.status_code == 201
    changed = await client.patch(
        f"{url}/{response.json()['id']}", json={"label_id": category["id"]}
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["label_id"] == category["id"]
    assert Decimal(changed.json()["amount"]) == Decimal(response.json()["amount"])


async def test_reimport_preserves_explicit_label_scope_without_marking_bank_data_edited(
    client,
) -> None:
    account = await _create_account(client, "Budget imported", "checking")
    await _commit(client, account["id"], "checking.qfx")
    url = f"/api/accounts/{account['id']}/ledger"
    entries = (await client.get(url)).json()["entries"]
    assert entries and all(entry["label_id"] is None for entry in entries)
    category = (
        await client.post("/api/labels", json={"name": "Explicit budget"})
    ).json()["id"]
    entry_id = entries[0]["id"]
    response = await client.patch(f"{url}/{entry_id}", json={"label_id": category})
    assert response.status_code == 200
    assert response.json()["status"] == entries[0]["status"]
    await _commit(client, account["id"], "checking.qfx")
    reloaded = (await client.get(url)).json()["entries"]
    assert len(reloaded) == len(entries)
    assert (
        next(row for row in reloaded if row["id"] == entry_id)["label_id"] == category
    )


async def test_latest_import_reporting_scopes_and_classifies_historical_labels() -> (
    None
):
    async with SessionFactory() as session:
        account_id = (
            await session.execute(
                text(
                    "INSERT INTO accounts (name, kind, opening_balance) "
                    "VALUES ('Import scope', 'checking', 0) RETURNING id"
                )
            )
        ).scalar_one()
        label_ids = [
            (
                await session.execute(
                    text("INSERT INTO labels (name) VALUES (:name) RETURNING id"),
                    {"name": name},
                )
            ).scalar_one()
            for name in ("Food", "Travel")
        ]

        async def add_history(payee: str, label_id: int, day: int) -> None:
            await session.execute(
                text(
                    "INSERT INTO ledger_entries "
                    "(account_id, date, amount, payee, source, label_id) "
                    "VALUES (:account, printf('2026-07-%02d', :day), -10, "
                    ":payee, 'manual', :label)"
                ),
                {"account": account_id, "day": day, "payee": payee, "label": label_id},
            )

        await add_history("Stable Payee", label_ids[0], 1)
        await add_history(" stable   payee ", label_ids[0], 2)
        await add_history("Conflict Payee", label_ids[0], 3)
        await add_history("conflict payee", label_ids[1], 4)

        batch_id = (
            await session.execute(
                text(
                    "INSERT INTO import_batches (source, completed_at) "
                    "VALUES ('money', '2026-08-28T12:00:00Z') RETURNING id"
                )
            )
        ).scalar_one()
        import_id = (
            await session.execute(
                text(
                    "INSERT INTO imports "
                    "(batch_id, account_id, inserted_count, skipped_count) "
                    "VALUES (:batch, :account, 5, 0) RETURNING id"
                ),
                {"batch": batch_id, "account": account_id},
            )
        ).scalar_one()
        for payee, amount, label_id in (
            ("STABLE PAYEE", "-20", None),
            ("Conflict Payee", "-30", None),
            ("Never Seen", "-40", None),
            ("Salary", "100", None),
            # Already labelled, so it is not part of the evidence remainder.
            ("Labelled Payee", "-50", label_ids[1]),
        ):
            await session.execute(
                text(
                    "INSERT INTO ledger_entries "
                    "(account_id, date, amount, payee, source, import_id, label_id) "
                    "VALUES (:account, '2026-08-28', :amount, :payee, "
                    "'money_imported', :import_id, :label)"
                ),
                {
                    "account": account_id,
                    "amount": amount,
                    "payee": payee,
                    "import_id": import_id,
                    "label": label_id,
                },
            )
        await session.commit()

        latest_rows = (
            await session.execute(
                text(
                    "SELECT payee, is_deposit, label_id, label_name FROM "
                    "agent_reporting_latest_import_entries ORDER BY lower(payee)"
                )
            )
        ).all()
        evidence = (
            await session.execute(
                text(
                    "SELECT payee_key, evidence_status, distinct_label_count, "
                    "consistent_label_id, consistent_label_name "
                    "FROM agent_reporting_latest_import_label_evidence "
                    "ORDER BY payee_key"
                )
            )
        ).all()

    assert latest_rows == [
        ("Conflict Payee", False, None, None),
        ("Labelled Payee", False, label_ids[1], "Travel"),
        ("Never Seen", False, None, None),
        ("Salary", True, None, None),
        ("STABLE PAYEE", False, None, None),
    ]
    assert evidence == [
        ("conflict payee", "conflicting", 2, None, None),
        ("never seen", "unseen", 0, None, None),
        ("stable payee", "consistent", 1, label_ids[0], "Food"),
    ]


async def test_import_auto_labels_from_multiple_similar_payees(client) -> None:
    """A QFX row inherits a label only after two similar historical examples."""
    inferred = await _auto_labelled_import(client, ["Transfers"])
    labels = (await client.get("/api/labels")).json()
    assert inferred == next(row["id"] for row in labels if row["name"] == "Transfers")


async def test_import_auto_label_tie_gives_no_label(client) -> None:
    """Two labels with equal support: the imported row stays unlabelled (#0304)."""
    assert await _auto_labelled_import(client, ["Transfers", "Rent"]) is None


async def test_label_find_or_create_case_insensitive(client) -> None:
    created = await client.post("/api/labels", json={"name": "Utilities"})
    assert created.status_code == 201
    same = await client.post("/api/labels", json={"name": "utilities"})
    assert same.status_code == 200
    assert same.json()["id"] == created.json()["id"]


async def test_create_label_default_palette_color(client) -> None:
    """AC.1(a)/AC.2 — a label created with no explicit color gets a palette color."""
    created = await client.post("/api/labels", json={"name": "defaulted"})
    assert created.status_code == 201
    color = created.json()["color"]
    assert color.startswith("#") and len(color) == 7
    assert color in LABEL_PALETTE
    assert created.json()["spending_visible"] is True


async def test_bulk_update_label_spending_visibility_is_atomic(client) -> None:
    first = (await client.post("/api/labels", json={"name": "visible"})).json()
    second = (await client.post("/api/labels", json={"name": "hidden"})).json()

    updated = await client.put(
        "/api/labels/spending-visibility",
        json={
            "labels": [
                {"id": first["id"], "spending_visible": False},
                {"id": second["id"], "spending_visible": True},
            ]
        },
    )
    assert updated.status_code == 200, updated.text
    listed = {row["id"]: row for row in (await client.get("/api/labels")).json()}
    assert listed[first["id"]]["spending_visible"] is False
    assert listed[second["id"]]["spending_visible"] is True

    rejected = await client.put(
        "/api/labels/spending-visibility",
        json={
            "labels": [
                {"id": first["id"], "spending_visible": True},
                {"id": 2_000_000_000, "spending_visible": False},
            ]
        },
    )
    assert rejected.status_code == 404
    listed = {row["id"]: row for row in (await client.get("/api/labels")).json()}
    assert listed[first["id"]]["spending_visible"] is False


async def test_create_label_explicit_color_kept_and_normalized(client) -> None:
    """AC.2 — an explicit color is kept (and normalized to lowercase hex)."""
    created = await client.post(
        "/api/labels", json={"name": "explicit", "color": " #FF0000 "}
    )
    assert created.status_code == 201
    assert created.json()["color"] == "#ff0000"


async def test_patch_label_color(client) -> None:
    """AC.5 — PATCH updates the color and subsequent reads reflect it."""
    label = (await client.post("/api/labels", json={"name": "recolor"})).json()
    old = label["color"]
    new_color = "#aabbcc"
    patched = await client.patch(
        f"/api/labels/{label['id']}", json={"color": new_color}
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["color"] == new_color

    listed = (await client.get("/api/labels")).json()
    row = next(t for t in listed if t["id"] == label["id"])
    assert row["color"] == new_color
    assert row["color"] != old


async def test_patch_label_color_invalid_hex_422(client) -> None:
    label = (await client.post("/api/labels", json={"name": "badcolor"})).json()
    resp = await client.patch(f"/api/labels/{label['id']}", json={"color": "red"})
    assert resp.status_code == 422


async def test_list_labels_usage_across_entities(client) -> None:
    """AC.4 — usage counts distinct ledger entries + distinct recurring series."""
    from app.db import SessionFactory

    acct = await _create_account(client, "Usage Bank", "checking")
    payee = await _create_payee(client, "Usage Co")
    label = (await client.post("/api/labels", json={"name": "groceries"})).json()

    # One ledger-entry reference on two distinct real entries (proves distinctness).
    entry = (
        await client.post(
            f"/api/accounts/{acct['id']}/ledger",
            json={"date": "2026-01-05", "amount": "25.00", "payee": "manual"},
        )
    ).json()
    entry2 = (
        await client.post(
            f"/api/accounts/{acct['id']}/ledger",
            json={"date": "2026-01-06", "amount": "30.00", "payee": "manual2"},
        )
    ).json()
    async with SessionFactory() as session:
        await repo.set_entry_label(session, entry["id"], label["id"])
        await repo.set_entry_label(session, entry2["id"], label["id"])
        await session.commit()

    # One recurring-series reference.
    await client.post(
        "/api/recurring",
        json={
            "kind": "bill",
            "payee_id": payee["id"],
            "account_id": acct["id"],
            "amount": "50.00",
            "frequency": "monthly",
            "next_date": "2026-02-15",
            "label_id": label["id"],
        },
    )

    labels = (await client.get("/api/labels")).json()
    row = next(t for t in labels if t["id"] == label["id"])
    # 2 distinct ledger entries + 1 distinct recurring series.
    assert row["usage"] == 3


async def test_delete_unused_label_succeeds_and_used_blocked(client) -> None:
    """AC.6 — unused label deletes (204 + disappears); used label blocks (409)."""
    from app.db import SessionFactory

    acct = await _create_account(client, "Delete Label", "checking")
    unused = (await client.post("/api/labels", json={"name": "unused"})).json()
    used = (await client.post("/api/labels", json={"name": "used"})).json()

    entry = (
        await client.post(
            f"/api/accounts/{acct['id']}/ledger",
            json={"date": "2026-01-05", "amount": "10.00", "payee": "X"},
        )
    ).json()
    async with SessionFactory() as session:
        await repo.set_entry_label(session, entry["id"], used["id"])
        await session.commit()

    # Unused -> 204 and disappears.
    del_unused = await client.delete(f"/api/labels/{unused['id']}")
    assert del_unused.status_code == 204
    remaining = (await client.get("/api/labels")).json()
    assert all(t["id"] != unused["id"] for t in remaining)

    # Used -> 409 and remains.
    del_used = await client.delete(f"/api/labels/{used['id']}")
    assert del_used.status_code == 409, del_used.text
    assert "used by" in del_used.json()["detail"]
    remaining = (await client.get("/api/labels")).json()
    assert any(t["id"] == used["id"] for t in remaining)


async def test_label_color_surfaces_in_ledger_and_recurring_grid(client) -> None:
    """AC.3 — every embedded LabelOut carries a non-empty color."""
    from app.db import SessionFactory

    acct = await _create_account(client, "Color Grid", "checking")
    payee = await _create_payee(client, "Colored Co")
    label = (await client.post("/api/labels", json={"name": "colored"})).json()
    assert label["color"].startswith("#")

    # Recurring grid embeds the label with its color.
    series = (
        await client.post(
            "/api/recurring",
            json={
                "kind": "bill",
                "payee_id": payee["id"],
                "account_id": acct["id"],
                "amount": "50.00",
                "frequency": "monthly",
                "next_date": "2026-02-15",
                "label_id": label["id"],
            },
        )
    ).json()
    assert series["label"] and series["label"]["color"] == label["color"]

    # Ledger list embeds the label with its color.
    entry = (
        await client.post(
            f"/api/accounts/{acct['id']}/ledger",
            json={"date": "2026-01-05", "amount": "25.00", "payee": "manual"},
        )
    ).json()
    async with SessionFactory() as session:
        await repo.set_entry_label(session, entry["id"], label["id"])
        await session.commit()
    page = await _ledger(client, acct["id"])
    row = next(e for e in page["entries"] if e["id"] == entry["id"])
    assert row["label"] and row["label"]["color"] == label["color"]


async def test_recurring_enter_labels_the_ledger_row(client) -> None:
    """The row takes the series label unless the Enter request names another."""
    acct = await _create_account(client, "Label Bank", "checking")
    payee = await _create_payee(client, "Labelled Co")
    label_a = (await client.post("/api/labels", json={"name": "utilities"})).json()
    label_b = (await client.post("/api/labels", json={"name": "water"})).json()
    row = (
        await client.post(
            "/api/recurring",
            json={
                "kind": "bill",
                "payee_id": payee["id"],
                "account_id": acct["id"],
                "amount": "40.00",
                "frequency": "monthly",
                "next_date": "2026-02-01",
                "label_id": label_a["id"],
            },
        )
    ).json()
    assert row["label"]["id"] == label_a["id"]

    async def enter(day: str, **extra: object) -> None:
        entered = await client.post(
            f"/api/recurring/{row['id']}/enter",
            json={
                "account_id": acct["id"],
                "date": day,
                "amount": "40.00",
                "payee_id": payee["id"],
                **extra,
            },
        )
        assert entered.status_code == 200, entered.text

    await enter("2026-02-01")
    await enter("2026-03-01", label_id=label_b["id"])
    await enter("2026-04-01", label_id=None)

    ledger = await _ledger(client, acct["id"])
    by_date = {
        e["date"]: (e["label"]["name"] if e["label"] else None)
        for e in ledger["entries"]
    }
    assert by_date == {
        "2026-02-01": "utilities",
        "2026-03-01": "water",
        "2026-04-01": None,
    }
    # Entering never changes the series' own label.
    series = (await client.get(f"/api/recurring/{row['id']}")).json()
    assert series["label"]["id"] == label_a["id"]


async def test_recurring_update_sets_and_clears_the_series_label(client) -> None:
    acct = await _create_account(client, "Relabel Bank", "checking")
    payee = await _create_payee(client, "Relabel Co")
    first = (await client.post("/api/labels", json={"name": "first"})).json()
    second = (await client.post("/api/labels", json={"name": "second"})).json()
    row = (
        await client.post(
            "/api/recurring",
            json={
                "kind": "bill",
                "payee_id": payee["id"],
                "account_id": acct["id"],
                "amount": "40.00",
                "frequency": "monthly",
                "next_date": "2026-02-01",
                "label_id": first["id"],
            },
        )
    ).json()
    url = f"/api/recurring/{row['id']}"

    replaced = (await client.patch(url, json={"label_id": second["id"]})).json()
    assert replaced["label"]["id"] == second["id"]
    # An edit without the key keeps the label.
    kept = (await client.patch(url, json={"memo": "renewal"})).json()
    assert kept["label"]["id"] == second["id"]
    cleared = (await client.patch(url, json={"label_id": None})).json()
    assert cleared["label"] is None
    missing = await client.patch(url, json={"label_id": 999999})
    assert missing.status_code == 404


@pytest.mark.parametrize("bank_labelled", [False, True])
async def test_reconcile_accept_labels_the_bank_row_only_when_unlabelled(
    client, bank_labelled: bool
) -> None:
    """Accepting sets the series label on the bank row only if it has none."""
    label = (await client.post("/api/labels", json={"name": "Housing"})).json()
    own = (await client.post("/api/labels", json={"name": "Imported"})).json()
    acct, series, venmo = await _reconcile_bill_setup(
        client, "Recon Labelled Bank", label["id"]
    )
    if bank_labelled:
        async with SessionFactory() as session:
            await repo.set_entry_label(session, venmo["id"], own["id"])
            await session.commit()

    await client.post(
        f"/api/accounts/{acct['id']}/ledger/{venmo['id']}/reconcile/match",
        json={"item_id": series["id"]},
    )
    response = await client.post(
        f"/api/accounts/{acct['id']}/ledger/{venmo['id']}/reconcile/accept"
    )
    assert response.status_code == 200, response.text

    ledger = await _ledger(client, acct["id"])
    row = next(e for e in ledger["entries"] if e["id"] == venmo["id"])
    assert row["label"]["id"] == (own["id"] if bank_labelled else label["id"])


async def test_ledger_search_label_filter_and_pagination(client) -> None:
    from app.db import SessionFactory

    acc_a = await _create_account(client, "Label-A", "checking")
    acc_b = await _create_account(client, "Label-B", "checking")

    e1 = await _post_manual(client, acc_a["id"], "2026-08-01", "-5.00", "Starbucks")
    e2 = await _post_manual(client, acc_a["id"], "2026-08-05", "-4.00", "Starbucks")
    await _post_manual(client, acc_b["id"], "2026-08-20", "-30.00", "Amazon")

    label_resp = await client.post("/api/labels", json={"name": "dining"})
    assert label_resp.status_code == 201, label_resp.text
    label_id = label_resp.json()["id"]

    async with SessionFactory() as session:
        await repo.set_entry_label(session, e1["id"], label_id)
        await repo.set_entry_label(session, e2["id"], label_id)
        await session.commit()

    # Label filter matches entries carrying that label (case-insensitive name).
    out = await _search(client, label="DINING")
    assert out["total_matches"] == 2
    assert {e["payee"] for e in out["entries"]} == {"Starbucks"}
    assert out["total_sum"] == "-9.00"

    # Reserved UI filter matches only entries without a label.
    out = await _search(client, label=repo.NO_LABEL_FILTER)
    assert out["total_matches"] == 1
    assert [e["payee"] for e in out["entries"]] == ["Amazon"]

    # Pagination: newest match first page (limit 1), then page older via before.
    out = await _search(client, limit=1)
    assert len(out["entries"]) == 1
    assert out["entries"][0]["payee"] == "Amazon"
    assert out["total_matches"] == 3
    assert out["prev_cursor"] is not None

    out = await _search(client, limit=1, before=out["prev_cursor"])
    assert len(out["entries"]) == 1
    assert out["entries"][0]["payee"] == "Starbucks"
    assert out["total_matches"] == 3


async def test_ledger_search_bulk_label_sets_replaces_and_clears(client) -> None:
    account = await _create_account(client, "Bulk", "checking")
    first = await _post_manual(client, account["id"], "2026-08-01", "-5.00", "Coffee")
    second = await _post_manual(client, account["id"], "2026-08-02", "-6.00", "Coffee")
    third = await _post_manual(client, account["id"], "2026-08-03", "-7.00", "Other")
    new_label = (await client.post("/api/labels", json={"name": "new"})).json()
    old_label = (await client.post("/api/labels", json={"name": "old"})).json()
    ids = [first["id"], second["id"], third["id"]]

    async def labels() -> dict[int, str | None]:
        async with SessionFactory() as session:
            found = await repo.list_entry_labels_many(session, ids)
        return {i: found[i].name if i in found else None for i in ids}

    async def selection(**body: object) -> dict:
        response = await client.post("/api/ledger/search/label-selection", json=body)
        assert response.status_code == 200, response.text
        return response.json()

    assert await selection(entry_ids=ids) == {"uniform": True, "label_id": None}

    initial = await client.post(
        "/api/ledger/search/bulk-label",
        json={"entry_ids": ids, "label_id": old_label["id"]},
    )
    assert initial.status_code == 200, initial.text
    assert await selection(entry_ids=ids) == {
        "uniform": True,
        "label_id": old_label["id"],
    }

    # Every Coffee match but the excluded one gets the new label instead.
    response = await client.post(
        "/api/ledger/search/bulk-label",
        json={
            "select_all": True,
            "q": "Coffee",
            "excluded_entry_ids": [second["id"]],
            "label_id": new_label["id"],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"updated_count": 1}
    assert await labels() == {
        first["id"]: "new",
        second["id"]: "old",
        third["id"]: "old",
    }
    assert await selection(entry_ids=ids) == {"uniform": False, "label_id": None}

    # A null label_id clears the selection's label.
    cleared = await client.post(
        "/api/ledger/search/bulk-label",
        json={"entry_ids": [first["id"], third["id"]], "label_id": None},
    )
    assert cleared.status_code == 200, cleared.text
    assert await labels() == {first["id"]: None, second["id"]: "old", third["id"]: None}

    missing = await client.post(
        "/api/ledger/search/bulk-label",
        json={"entry_ids": [first["id"]], "label_id": 999999},
    )
    assert missing.status_code == 404
    # label_id is a required key: an omitted one is not read as "clear".
    omitted = await client.post(
        "/api/ledger/search/bulk-label", json={"entry_ids": [first["id"]]}
    )
    assert omitted.status_code == 422


async def _auto_labelled_import(client, history: list[str]) -> int | None:
    """Label two similar Venmo rows per name in ``history``, import, read back.

    Returns the label the imported Venmo row was given, if any.
    """
    from sqlalchemy import select

    from app.models import LedgerEntry

    acct = await _create_account(client, "Auto-label Bank", "checking")
    for index, name in enumerate(history):
        label = (await client.post("/api/labels", json={"name": name})).json()
        entry_ids: list[int] = []
        for day, payee in ((1, "Withdrawal Venmo 123"), (2, "WITHDRAWAL VENMO 456")):
            entry = (
                await client.post(
                    f"/api/accounts/{acct['id']}/ledger",
                    json={
                        "date": f"2026-01-{index * 2 + day:02d}",
                        "amount": "-30.00",
                        "payee": payee,
                    },
                )
            ).json()
            entry_ids.append(entry["id"])
        async with SessionFactory() as session:
            await repo.set_entries_label(session, entry_ids, label["id"])
            await session.commit()

    await _commit(client, acct["id"], "bank_verbose.qfx")

    async with SessionFactory() as session:
        return await session.scalar(
            select(LedgerEntry.label_id).where(
                LedgerEntry.account_id == acct["id"],
                LedgerEntry.fitid == "verbose-fixture-01",
            )
        )
