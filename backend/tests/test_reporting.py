"""What replaced the role and the grants (story #0304).

`midinero_ro` held `USAGE` on one schema, `SELECT` on its views and `EXECUTE` on
one function, and nothing else. There is no role here, so the boundary is three
mechanisms — curated views, an authorizer, and a read-only connection — and the
question this module answers is the one the issue asked: *what should a reader
check to convince themselves it is still curated?*

The answer is here rather than in prose: the source-table allowlist is
**derived from the views themselves** rather than trusted, and every table in
the schema is classified.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from app import reporting
from app.models import Base

TODAY = dt.date(2026, 9, 13)

#: Tables that must never be reachable by any path. Named rather than derived,
#: because the point is to state out loud what the boundary is protecting.
SENSITIVE_TABLES = (
    "chat_messages",
    "chat_tool_calls",
    "chat_sessions",
    "chat_turns",
    "memories",
    "account_identifiers",
)


@pytest.fixture
def connection(tmp_path: Path) -> sqlite3.Connection:
    """A read-only connection with the views, the functions and the authorizer."""
    path = tmp_path / "reporting.test.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    engine.dispose()

    writer = sqlite3.connect(path)
    reporting.register_functions(writer, today=lambda: TODAY)
    for statement in reporting.create_views_sql():
        writer.execute(statement)
    writer.commit()
    writer.close()

    reader = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    reporting.register_functions(reader, today=lambda: TODAY)
    reader.execute("PRAGMA query_only = ON")
    yield reader
    reader.close()


# ---- the surface itself -----------------------------------------------------


def test_every_curated_relation_compiles_and_has_the_prefix(
    connection: sqlite3.Connection,
) -> None:
    for relation in reporting.CURATED_VIEWS:
        assert relation.name.startswith(reporting.RELATION_PREFIX)
        connection.execute(f"SELECT * FROM {relation.name} LIMIT 0")
    assert reporting.FORECAST_RELATION.startswith(reporting.RELATION_PREFIX)


def test_no_curated_relation_collides_with_a_base_table() -> None:
    """Why the prefix exists: a view called `accounts` would be unreachable.

    Attaching the file under the alias `agent_reporting` gives a namespace, but
    it names the whole database — so every curated name would collide with the
    table it derives from. The prefix is what keeps them distinct.
    """
    assert reporting.CURATED_RELATIONS.isdisjoint(set(Base.metadata.tables))


def test_money_columns_say_their_unit(connection: sqlite3.Connection) -> None:
    """A column the model could read as dollars is the expensive mistake.

    Every money column is integer minor units, so every one of them ends in
    `_cents` — that, and `money()`, is the whole contract change (#0302/#0304).
    """
    money_columns = {"amount", "balance", "total", "limit", "owed", "credit", "fees"}
    for relation in reporting.CURATED_VIEWS:
        cursor = connection.execute(f"SELECT * FROM {relation.name} LIMIT 0")
        for column in (item[0] for item in cursor.description or ()):
            looks_monetary = any(word in column for word in money_columns)
            # `_overridden` is a flag about an amount, not one (#0322).
            if looks_monetary and not column.endswith(
                (
                    "_cents",
                    "_millipercent",
                    "_micros",
                    "_count",
                    "_day",
                    "_asof",
                    "_overridden",
                )
            ):
                pytest.fail(f"{relation.name}.{column} does not name its unit")


def test_the_forecast_relation_is_not_a_view(
    connection: sqlite3.Connection,
) -> None:
    """It is materialized per query from the Python projection, not defined here.

    That is what kills the twin: `forecast()` used to be a second implementation
    of `app/forecast.py` in SQL, and migration 0023 and bug #0163 are what the
    drift cost.
    """
    assert reporting.FORECAST_RELATION not in {
        relation.name for relation in reporting.CURATED_VIEWS
    }
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        connection.execute(f"SELECT * FROM {reporting.FORECAST_RELATION}")


# ---- the source-table allowlist, derived rather than trusted ----------------


def _source_tables(connection: sqlite3.Connection) -> set[str]:
    """Every base table the curated views actually read, from SQLite itself."""
    seen: set[str] = set()

    def record(action: int, arg1: str | None, *_rest: object) -> int:
        if action == sqlite3.SQLITE_READ and arg1 in set(Base.metadata.tables):
            seen.add(arg1)
        return sqlite3.SQLITE_OK

    connection.set_authorizer(record)
    try:
        for relation in reporting.CURATED_VIEWS:
            connection.execute(f"SELECT * FROM {relation.name}").fetchall()
    finally:
        connection.set_authorizer(None)
    return seen


def test_the_source_allowlist_is_exactly_what_the_views_read(
    connection: sqlite3.Connection,
) -> None:
    """The allowlist cannot drift from the views, because this derives it.

    A view that starts reading a new table fails here until the allowlist says
    so — which is the review moment, since that table becomes row-countable.
    """
    assert _source_tables(connection) == set(reporting.VIEW_SOURCE_TABLES)


def test_no_sensitive_table_is_a_view_source(
    connection: sqlite3.Connection,
) -> None:
    """The concession in `authorize` reaches only view sources; these are not."""
    for table in SENSITIVE_TABLES:
        assert table not in reporting.VIEW_SOURCE_TABLES


# ---- the authorizer ---------------------------------------------------------


def _run(connection: sqlite3.Connection, sql: str) -> list[tuple[object, ...]]:
    connection.set_authorizer(reporting.authorize)
    try:
        return connection.execute(sql).fetchall()
    finally:
        connection.set_authorizer(None)


def test_a_curated_relation_is_readable(connection: sqlite3.Connection) -> None:
    assert _run(connection, "SELECT count(*) FROM agent_reporting_accounts") == [(0,)]


def test_latest_import_evidence_is_readable_with_authorizer(
    connection: sqlite3.Connection,
) -> None:
    assert (
        _run(connection, "SELECT * FROM agent_reporting_latest_import_label_evidence")
        == []
    )


def test_a_count_over_a_curated_relation_survives_view_flattening(
    connection: sqlite3.Connection,
) -> None:
    """The one concession, exercised: without it this ordinary query fails."""
    assert _run(
        connection,
        "WITH scoped AS (SELECT * FROM agent_reporting_ledger_entries) "
        "SELECT count(*) FROM scoped",
    ) == [(0,)]


@pytest.mark.parametrize("table", SENSITIVE_TABLES)
def test_a_sensitive_table_is_refused_every_way(
    connection: sqlite3.Connection, table: str
) -> None:
    """Column read, row count, and through a CTE — the three shapes."""
    for sql in (
        f"SELECT * FROM {table}",
        f"SELECT count(*) FROM {table}",
        f"WITH s AS (SELECT * FROM {table}) SELECT count(*) FROM s",
    ):
        with pytest.raises(sqlite3.DatabaseError):
            _run(connection, sql)


@pytest.mark.parametrize("table", sorted(reporting.VIEW_SOURCE_TABLES))
def test_a_view_source_gives_up_no_column_directly(
    connection: sqlite3.Connection, table: str
) -> None:
    """A source table is row-countable through flattening, never readable.

    The row count is information the curated views already publish every row of,
    which is why the concession costs nothing. A column is not.
    """
    with pytest.raises(sqlite3.DatabaseError):
        _run(connection, f"SELECT * FROM {table}")


def test_every_table_in_the_schema_is_curated_or_refused(
    connection: sqlite3.Connection,
) -> None:
    """The enumeration the issue asked for, over the whole file.

    A table added later is refused by default: the allowlist names what is
    reachable rather than what is not.
    """
    for table in sorted(Base.metadata.tables):
        assert table not in reporting.CURATED_RELATIONS
        with pytest.raises(sqlite3.DatabaseError):
            _run(connection, f"SELECT * FROM {table} LIMIT 1")


def test_saved_grid_layouts_are_refused(connection: sqlite3.Connection) -> None:
    """Presentation, not books: not a view source, refused like any table (#0437)."""
    assert "grid_layouts" in Base.metadata.tables
    assert "grid_layouts" not in reporting.VIEW_SOURCE_TABLES
    for sql in (
        "SELECT * FROM grid_layouts",
        "SELECT count(*) FROM grid_layouts",
        "WITH g AS (SELECT grid_id FROM grid_layouts) SELECT * FROM g",
    ):
        with pytest.raises(sqlite3.DatabaseError):
            _run(connection, sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT randomblob(4)",
        "SELECT load_extension('x')",
        "SELECT sqlite_version()",
    ],
)
def test_an_unallowlisted_function_is_refused(
    connection: sqlite3.Connection, sql: str
) -> None:
    with pytest.raises(sqlite3.Error):
        _run(connection, sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT money(-1250)",
        "SELECT local_today()",
        "SELECT payee_key('  Market   Square ')",
    ],
)
def test_the_registered_functions_are_callable(
    connection: sqlite3.Connection, sql: str
) -> None:
    assert _run(connection, sql)


def test_local_today_is_the_apps_date_not_utc(
    connection: sqlite3.Connection,
) -> None:
    """Bug #0190's single date basis, as a per-connection function (#0304)."""
    assert _run(connection, "SELECT local_today()") == [(TODAY.isoformat(),)]


# ---- money formatting is exact ----------------------------------------------


def test_money_round_trips_through_sqlite_exactly(
    connection: sqlite3.Connection,
) -> None:
    """`money()` runs in SQLite, over integers, and never touches a float."""
    assert _run(connection, "SELECT money(-32694542)") == [("-326945.42",)]
    assert _run(connection, "SELECT money(sum(x)) FROM (SELECT 1 AS x)") == [("0.01",)]


def test_to_cents_is_the_storage_unit() -> None:
    from decimal import Decimal  # noqa: PLC0415

    assert reporting.to_cents(Decimal("-12.50")) == -1250
    assert reporting.to_cents("0") == 0
    assert reporting.to_cents(5) == 500


# ---- the forecast horizon ---------------------------------------------------


def test_the_forecast_span_is_the_bound_the_old_function_enforced() -> None:
    """`_validate_forecast_span` refused a span wider than 3,660 days.

    The relation is materialized over exactly that horizon, so the bound still
    bounds it and the model filters `due_date` inside it.
    """
    start, end = reporting.forecast_span(TODAY)
    assert (end - start).days + 1 == (
        reporting.MAX_FORECAST_SPAN_DAYS + reporting.FORECAST_PAST_DAYS
    )
    assert end - TODAY == dt.timedelta(days=reporting.MAX_FORECAST_SPAN_DAYS - 1)
    assert TODAY - start == dt.timedelta(days=reporting.FORECAST_PAST_DAYS)
