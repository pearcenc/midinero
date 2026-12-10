"""The agent's read-only SQL: what it may run, and what it may reach (#0114).

Rewritten by #0304. The PostgreSQL executor needed a fake `asyncpg` pool to test
at all; the SQLite one runs against a real database a test creates in a
`tmp_path`, so almost every assertion here is about the real thing rather than a
stand-in.

The boundary is three layers deep — a read-only file handle, `PRAGMA
query_only`, and an authorizer that allows only curated relations and
allowlisted functions — and the tests are grouped that way: the validator's
refusals, then the *database's* refusals, then the bounds.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine

import app.sql_query as sql_query
from app import reporting
from app.config import Settings
from app.models import Base
from app.reporting import money
from app.sql_query import (
    FinancialQueryError,
    _json_value,
    execute_financial_query,
    financial_query_metrics,
    financial_query_status,
    validate_financial_sql,
)

TODAY = dt.date(2026, 9, 13)


# ---- the validator: a useful refusal before the database sees anything ------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT account_name, sum(current_balance_cents) "
        "FROM agent_reporting_accounts GROUP BY 1",
        "WITH scoped AS (SELECT * FROM agent_reporting_ledger_entries "
        "WHERE date >= '2026-01-01') SELECT count(*), sum(amount_cents) FROM scoped",
        "-- bounded\nSELECT count(*) FROM agent_reporting_ledger_entries;",
        "SELECT money(sum(amount_cents)) FROM agent_reporting_ledger_entries",
        "SELECT * FROM agent_reporting_forecast WHERE due_date <= local_today()",
    ],
)
def test_validate_allows_one_read_statement(sql: str) -> None:
    assert validate_financial_sql(sql) == sql.strip()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM agent_reporting_ledger_entries "
        "WHERE amount_cents < 0 AND (payee IS NOT NULL OR memo IS NOT NULL)",
        "SELECT * FROM agent_reporting_ledger_entries WHERE NOT (amount_cents = 0)",
        "SELECT e.* FROM agent_reporting_ledger_entries e WHERE EXISTS "
        "(SELECT 1 FROM agent_reporting_labels t "
        "WHERE t.label_id = e.label_id)",
        "SELECT strftime('%Y-%m', date) FROM agent_reporting_ledger_entries",
        "SELECT CASE WHEN sum(amount_cents) = 0 THEN NULL "
        "ELSE abs(sum(amount_cents)) END FROM agent_reporting_ledger_entries",
        "SELECT count(*) FILTER (WHERE amount_cents < 0) "
        "FROM agent_reporting_ledger_entries",
        "SELECT row_number() OVER (ORDER BY date) FROM agent_reporting_ledger_entries",
    ],
)
def test_validate_allows_the_expressions_the_contract_names(sql: str) -> None:
    assert validate_financial_sql(sql) == sql


@pytest.mark.parametrize(
    "sql",
    [
        "",
        "DELETE FROM agent_reporting_ledger_entries",
        "WITH changed AS (UPDATE ledger_entries SET amount=0 RETURNING *) "
        "SELECT * FROM changed",
        "SELECT 1; SELECT 2",
        "PRAGMA query_only",
        "ATTACH DATABASE ':memory:' AS x",
        "SELECT * FROM main.agent_reporting_accounts",
        "SELECT * FROM sqlite_master",
        'SELECT "randomblob"(4)',
        "SELECT * FROM accounts",
        "SELECT * FROM chat_messages",
        "SELECT * FROM memories",
        "SELECT amount INTO copied FROM agent_reporting_ledger_entries",
        "SELECT load_extension('evil')",
    ],
)
def test_validate_rejects_mutation_escape_and_uncurated_relations(sql: str) -> None:
    with pytest.raises(FinancialQueryError):
        validate_financial_sql(sql)


def test_the_refusal_names_what_was_wrong() -> None:
    """A model that cannot tell why it was refused writes the same query again."""
    with pytest.raises(FinancialQueryError, match="chat_messages"):
        validate_financial_sql("SELECT * FROM chat_messages")
    with pytest.raises(FinancialQueryError, match="randomblob"):
        validate_financial_sql("SELECT randomblob(4)")
    with pytest.raises(FinancialQueryError, match="schema-qualified"):
        validate_financial_sql("SELECT * FROM main.agent_reporting_accounts")


def test_validator_ignores_keywords_and_semicolons_inside_literals_and_comments() -> (
    None
):
    sql = "SELECT 'delete; drop', account_name FROM agent_reporting_accounts -- update;"
    assert validate_financial_sql(sql) == sql


def test_a_with_query_may_name_its_own_ctes() -> None:
    sql = (
        "WITH grouped AS (SELECT payee, sum(amount_cents) AS total "
        "FROM agent_reporting_ledger_entries GROUP BY payee), "
        "whole AS (SELECT sum(amount_cents) AS total "
        "FROM agent_reporting_ledger_entries) "
        "SELECT * FROM grouped CROSS JOIN whole"
    )
    assert validate_financial_sql(sql) == sql


def test_json_values_keep_money_and_temporal_values_exact() -> None:
    assert _json_value(Decimal("123.4500")) == "123.4500"
    assert _json_value(dt.date(2026, 8, 26)) == "2026-08-26"
    assert _json_value(None) is None
    with pytest.raises(FinancialQueryError, match="binary"):
        _json_value(b"\x00")
    with pytest.raises(FinancialQueryError, match="unsupported"):
        _json_value(object())


# ---- money is exact integer cents, and `money()` presents it ---------------


@pytest.mark.parametrize(
    ("cents", "formatted"),
    [
        (0, "0.00"),
        (1, "0.01"),
        (-1, "-0.01"),
        (-1250, "-12.50"),
        (-32694542, "-326945.42"),
        (10**15, "10000000000000.00"),
        (None, None),
    ],
)
def test_money_formats_exactly_and_never_through_a_float(
    cents: int | None, formatted: str | None
) -> None:
    assert money(cents) == formatted


# ---- the database's own refusals -------------------------------------------


@pytest.fixture
def database(tmp_path: Path) -> Path:
    """A real application database with the curated views on it."""
    path = tmp_path / "reporting.test.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    engine.dispose()

    connection = sqlite3.connect(path)
    reporting.register_functions(connection, today=lambda: TODAY)
    for statement in reporting.create_views_sql():
        connection.execute(statement)
    connection.execute(
        "INSERT INTO accounts (id, name, kind, opening_balance) "
        "VALUES (1, 'Checking', 'checking', 10000)"
    )
    # A chat transcript, so "the model cannot read this" is a claim about real
    # content rather than an empty table.
    connection.execute(
        "INSERT INTO chat_sessions (id, uid, title, archived, created_at, "
        "updated_at) VALUES (1, '00000000000000000000000000000001', 'secret', "
        "0, '2026-09-13 00:00:00', '2026-09-13 00:00:00')"
    )
    connection.execute(
        "INSERT INTO chat_messages (id, session_id, role, content, created_at) "
        "VALUES (1, 1, 'user', 'my bank password is hunter2', "
        "'2026-09-13 00:00:00')"
    )
    connection.commit()
    connection.close()
    return path


def _settings(database: Path) -> Settings:
    return Settings(_env_file=None, database_url=f"sqlite+aiosqlite:///{database}")


async def _run(database: Path, sql: str) -> dict[str, Any]:
    payload = await execute_financial_query(_settings(database), sql)
    return dict(json.loads(payload))


async def test_the_curated_surface_is_readable(database: Path) -> None:
    result = await _run(
        database,
        "SELECT account_name, money(current_balance_cents) AS balance "
        "FROM agent_reporting_accounts",
    )
    assert result["rows"] == [["Checking", "100.00"]]


async def test_every_table_in_the_file_is_curated_or_refused(database: Path) -> None:
    """The property `midinero_ro`'s grants had, enumerated rather than assumed.

    A table added to the schema later is refused by default, because the
    authorizer allowlist names relations rather than excluding them.
    """
    connection = sqlite3.connect(database)
    tables = [
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%'"
        )
    ]
    connection.close()
    assert len(tables) > 20, "the schema should have many tables to refuse"

    for table in tables:
        assert table not in reporting.CURATED_RELATIONS, (
            f"{table} is a base table and must never be a curated relation name"
        )
        with pytest.raises(FinancialQueryError):
            await _run(database, f"SELECT * FROM {table} LIMIT 1")


async def test_the_chat_transcript_is_not_reachable(database: Path) -> None:
    """The concrete thing a re-derived surface would leak."""
    for sql in (
        "SELECT content FROM chat_messages",
        "SELECT * FROM chat_tool_calls",
        "SELECT * FROM memories",
        "SELECT * FROM account_identifiers",
    ):
        with pytest.raises(FinancialQueryError):
            await _run(database, sql)


async def test_the_authorizer_refuses_a_base_table_the_validator_let_through(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The layers are independent, which is the point of having two.

    With the validator's relation check disabled, the database still refuses —
    so a hole in the token scan is not a hole in the boundary.
    """
    monkeypatch.setattr(sql_query, "validate_financial_sql", lambda sql: sql.strip())
    with pytest.raises(FinancialQueryError, match="outside the reporting surface"):
        await _run(database, "SELECT content FROM chat_messages")


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO labels (name, color) VALUES ('x', '#000000')",
        "UPDATE accounts SET name = 'x'",
        "DELETE FROM accounts",
        "CREATE TABLE t (x)",
        "DROP VIEW agent_reporting_accounts",
        "ATTACH DATABASE ':memory:' AS other",
        "PRAGMA query_only = OFF",
    ],
)
async def test_a_write_is_impossible_at_the_connection(
    database: Path, monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    """Proved past the validator, which would have refused all of these anyway."""
    monkeypatch.setattr(
        sql_query, "validate_financial_sql", lambda statement: statement
    )
    with pytest.raises(FinancialQueryError):
        await _run(database, sql)

    connection = sqlite3.connect(database)
    try:
        assert connection.execute("SELECT count(*) FROM accounts").fetchone()[0] == 1
        assert connection.execute("SELECT name FROM accounts").fetchone()[0] == (
            "Checking"
        )
    finally:
        connection.close()


async def test_the_file_handle_itself_is_read_only(database: Path) -> None:
    """The outermost layer, independent of pragma and authorizer."""
    connection = sql_query._open_reader(database)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("INSERT INTO labels (name, color) VALUES ('x', '#000')")
    finally:
        connection.close()


# ---- the bounds -------------------------------------------------------------


async def test_the_column_bound_is_enforced(database: Path) -> None:
    columns = ", ".join(f"{index} AS c{index}" for index in range(50))
    with pytest.raises(FinancialQueryError, match="more than 40 columns"):
        await _run(database, f"SELECT {columns}")


async def test_the_row_bound_fails_instead_of_truncating(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sql_query, "MAX_ROWS", 3)
    with pytest.raises(FinancialQueryError, match="exceeds 3 rows"):
        await _run(
            database,
            "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n "
            "WHERE x < 10) SELECT x FROM n",
        )


async def test_the_cell_bound_is_enforced(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sql_query, "MAX_CELL_BYTES", 8)
    with pytest.raises(FinancialQueryError, match="cell larger than"):
        await _run(database, "SELECT 'a value well past the bound' AS wide")


async def test_rows_above_the_recommended_budget_are_withheld(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sql_query, "RECOMMENDED_ROWS", 2)
    result = await _run(
        database,
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n "
        "WHERE x < 5) SELECT x FROM n",
    )
    assert result["complete"] is False
    assert result["recommended_budget_exceeded"] is True
    assert result["rows"] == []
    assert result["row_count"] == 5


async def test_an_explicit_limit_is_a_deliberate_detail_request(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sql_query, "RECOMMENDED_ROWS", 2)
    result = await _run(
        database,
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n "
        "WHERE x < 5) SELECT x FROM n LIMIT 5",
    )
    assert result["complete"] is True
    assert len(result["rows"]) == 5


async def test_a_runaway_statement_times_out_and_is_counted(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PostgreSQL's ``statement_timeout``, as a progress handler (#0304)."""
    before = dict(financial_query_metrics())
    monkeypatch.setattr(sql_query, "STATEMENT_TIMEOUT_MS", 50)
    with pytest.raises(FinancialQueryError, match="timed out"):
        await _run(
            database,
            "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) "
            "SELECT count(*) FROM n",
        )
    after = dict(financial_query_metrics())
    assert int(after["timeouts"]) == int(before["timeouts"]) + 1


async def test_the_error_never_carries_a_path_or_a_schema(database: Path) -> None:
    """A sanitized failure is what the model and the audit both see."""
    with pytest.raises(FinancialQueryError) as excinfo:
        await _run(database, "SELECT no_such_column FROM agent_reporting_accounts")
    message = str(excinfo.value)
    assert "no_such_column" in message
    assert str(database) not in message


async def test_counters_move_for_rejections_and_completions(database: Path) -> None:
    before = dict(financial_query_metrics())
    await _run(database, "SELECT 1 AS one")
    with pytest.raises(FinancialQueryError):
        await _run(database, "DELETE FROM accounts")
    after = dict(financial_query_metrics())
    assert int(after["attempts"]) == int(before["attempts"]) + 2
    assert int(after["completed"]) == int(before["completed"]) + 1
    assert int(after["rejected"]) == int(before["rejected"]) + 1
    assert after["pool_initialized"] is False


async def test_concurrency_is_bounded(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two at a time, as it always was — now over threads, not pool connections."""
    peak = 0
    active = 0
    lock = asyncio.Lock()
    original = sql_query._execute_sync

    def counted(*args: Any, **kwargs: Any) -> Any:
        nonlocal peak, active
        active += 1
        peak = max(peak, active)
        try:
            return original(*args, **kwargs)
        finally:
            active -= 1

    monkeypatch.setattr(sql_query, "_execute_sync", counted)
    async with lock:
        pass
    await asyncio.gather(
        *(_run(database, "SELECT 1 AS one") for _ in range(6)),
    )
    assert peak <= sql_query.MAX_CONCURRENT_QUERIES


# ---- availability ------------------------------------------------------------


async def test_availability_reports_the_curated_surface(database: Path) -> None:
    status = await financial_query_status(_settings(database))
    assert status.available is True
    assert status.reason is None


async def test_availability_fails_closed_without_the_views(tmp_path: Path) -> None:
    path = tmp_path / "empty.test.db"
    sqlite3.connect(path).close()
    status = await financial_query_status(
        Settings(_env_file=None, database_url=f"sqlite+aiosqlite:///{path}")
    )
    assert status.available is False
    assert "migrations" in (status.reason or "")


async def test_there_is_no_second_connection_to_point_elsewhere() -> None:
    """What replaced bug #0218's established-by-connecting guard (#0304).

    The property is the same and now holds by construction: the agent opens the
    application's own database URL, so there is nothing to configure and nothing
    to point at another database.
    """
    settings = Settings(
        _env_file=None, database_url="sqlite+aiosqlite:////tmp/somewhere.db"
    )
    assert not hasattr(settings, "agent_database_url")
    assert sql_query.database_path(settings) == Path("/tmp/somewhere.db")


async def test_an_in_memory_database_has_no_agent_connection() -> None:
    settings = Settings(_env_file=None, database_url="sqlite+aiosqlite:///:memory:")
    assert sql_query.database_path(settings) is None
    status = await financial_query_status(settings)
    assert status.available is False
    with pytest.raises(FinancialQueryError, match="not configured"):
        await execute_financial_query(settings, "SELECT 1")


async def test_closing_the_pool_is_a_no_op_seam() -> None:
    assert await sql_query.close_financial_query_pool() is None


async def test_a_cte_may_wrap_a_curated_relation(database: Path) -> None:
    """`WITH scoped AS (SELECT * FROM …)` is the shape the contract recommends."""
    result = await _run(
        database,
        "WITH scoped AS (SELECT * FROM agent_reporting_accounts) "
        "SELECT count(*) AS n FROM scoped",
    )
    assert result["rows"] == [[1]]


def test_a_cte_may_not_shadow_a_curated_relation() -> None:
    """The one case the authorizer cannot decide for itself (#0304).

    SQLite reports a CTE's name in the same argument as a view's, so a CTE named
    after a curated relation would look, inside the callback, like that relation
    reading its own source. The validator refuses the name.
    """
    with pytest.raises(FinancialQueryError, match="named after a reporting relation"):
        validate_financial_sql(
            "WITH agent_reporting_accounts AS (SELECT * FROM chat_messages) "
            "SELECT * FROM agent_reporting_accounts"
        )


async def test_like_and_glob_operators_read_only_curated_columns(
    database: Path,
) -> None:
    for operator, pattern in (("LIKE", "%Checking%"), ("GLOB", "*Checking*")):
        result = await _run(
            database,
            f"SELECT account_name FROM agent_reporting_accounts WHERE account_name {operator} '{pattern}'",
        )
        assert result["rows"]
    with pytest.raises(FinancialQueryError):
        await _run(
            database, "SELECT content FROM chat_messages WHERE content LIKE '%secret%'"
        )
