"""Bounded execution for the agent's single read-only SQL statement (#0114).

The statement runs against the curated relations in :mod:`app.reporting`, on a
connection that is read-only three times over — a read-only file handle,
``PRAGMA query_only``, and an authorizer that allows only curated reads and
allowlisted functions. See that module for what replaced the `midinero_ro` role
and its grants.

**There is no second DSN to configure any more (#0304).** Bug #0218 established
that the agent's connection may only reach the database the application is
serving, and made that a fact established by connecting rather than inferred
from two settings. With one file the property is stronger and needs no
machinery: the agent opens *the application's own database URL*, read-only.
There is nothing to point somewhere else, so `MIDINERO_AGENT_DATABASE_URL` and
`app/agent_dsn.py` are gone rather than ported.

`sqlite3` is synchronous, so a query runs in a worker thread. The bounds are the
same numbers they were; what changed is how three of them are expressed:

* the **statement timeout** is a progress handler that aborts at a deadline,
  where PostgreSQL had ``statement_timeout``;
* the **lock timeout** is ``busy_timeout``;
* **concurrency** is still the semaphore, now over threads rather than pool
  connections.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
import sqlite3
import time
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app import clock, reporting
from app.config import Settings

MAX_SQL_CHARS = 12_000
MAX_ROWS = 1_000
MAX_COLUMNS = 40
MAX_CELL_BYTES = 20_000
MAX_RESPONSE_BYTES = 250_000
RECOMMENDED_ROWS = 200
RECOMMENDED_RESPONSE_BYTES = 50_000
STATEMENT_TIMEOUT_MS = 15_000
LOCK_TIMEOUT_MS = 1_000
MAX_CONCURRENT_QUERIES = 2

#: How often the progress handler runs, in VDBE instructions. Small enough that
#: a runaway statement is stopped promptly, large enough not to matter.
_PROGRESS_INSTRUCTIONS = 1_000

_QUERY_SLOTS = asyncio.Semaphore(MAX_CONCURRENT_QUERIES)


@dataclass
class _QueryMetrics:
    attempts: int = 0
    active: int = 0
    completed: int = 0
    rejected: int = 0
    errors: int = 0
    timeouts: int = 0


_METRICS = _QueryMetrics()


class FinancialQueryError(RuntimeError):
    """A bounded, model-safe query failure with no driver/credential detail."""


class _FinancialQueryTimeout(FinancialQueryError):
    """Internal marker used to count sanitized statement timeouts."""


# `end` is deliberately absent: `CASE … END` is ordinary SQL, and the
# transaction statement it would also catch is already refused by the rule that
# the first token must be `select` or `with`.
_FORBIDDEN = frozenset(
    {
        "alter",
        "analyze",
        "attach",
        "begin",
        "commit",
        "create",
        "delete",
        "detach",
        "drop",
        "grant",
        "insert",
        "into",
        "pragma",
        "reindex",
        "release",
        "replace",
        "rollback",
        "savepoint",
        "set",
        "truncate",
        "update",
        "vacuum",
    }
)

#: Keywords that look like a function call to the ``name(`` scan below. The
#: authorizer is the real gate on functions; this only keeps the validator from
#: rejecting ordinary SQL.
_FUNCTION_LIKE_SQL = frozenset(
    {
        "all",
        "and",
        "any",
        "as",
        "between",
        "case",
        "cast",
        "distinct",
        "else",
        "exists",
        "filter",
        "from",
        "group",
        "having",
        "in",
        "join",
        "limit",
        "not",
        "on",
        "or",
        "order",
        "over",
        "partition",
        "recursive",
        "select",
        "then",
        "union",
        "using",
        "values",
        "when",
        "where",
        "with",
    }
)


def _code_only(sql: str) -> str:
    """Replace comments and quoted literals/identifiers before token checks."""
    out: list[str] = []
    i = 0
    state = "code"
    while i < len(sql):
        pair = sql[i : i + 2]
        char = sql[i]
        if state == "code":
            if pair == "--":
                state = "line_comment"
                out.extend("  ")
                i += 2
                continue
            if pair == "/*":
                state = "block_comment"
                out.extend("  ")
                i += 2
                continue
            if char in '"`':
                # The reporting contract uses simple lowercase identifiers.
                # Rejecting quoted identifiers prevents spelling a relation or
                # function in a form the token checks cannot see.
                raise FinancialQueryError("quoted SQL identifiers are not allowed")
            if char == "[":
                raise FinancialQueryError("quoted SQL identifiers are not allowed")
            if char == "'":
                state = "string"
                out.append(" ")
                i += 1
                continue
            out.append(char)
            i += 1
            continue
        if state == "line_comment":
            out.append("\n" if char == "\n" else " ")
            if char == "\n":
                state = "code"
            i += 1
            continue
        if state == "block_comment":
            if pair == "*/":
                out.extend("  ")
                i += 2
                state = "code"
            else:
                out.append(" ")
                i += 1
            continue
        if state == "string":
            if char == "'" and sql[i + 1 : i + 2] == "'":
                out.extend("  ")
                i += 2
            elif char == "'":
                out.append(" ")
                i += 1
                state = "code"
            else:
                out.append(" ")
                i += 1
            continue
    if state in {"string", "block_comment"}:
        raise FinancialQueryError("SQL contains an unterminated quote or comment")
    return "".join(out)


def validate_financial_sql(sql: str) -> str:
    """Reject a statement before the database sees it.

    The authorizer is the boundary; this is the layer that gives the model a
    *useful* refusal instead of "not authorized", and that keeps a statement
    shape the authorizer does not model (a second statement, a huge one) out.
    """
    statement = sql.strip()
    if not statement:
        raise FinancialQueryError("SQL statement is required")
    if len(statement) > MAX_SQL_CHARS:
        raise FinancialQueryError(f"SQL exceeds the {MAX_SQL_CHARS}-character limit")
    code = _code_only(statement)
    semicolons = [i for i, char in enumerate(code) if char == ";"]
    if semicolons and (len(semicolons) != 1 or code[semicolons[0] + 1 :].strip()):
        raise FinancialQueryError("exactly one SQL statement is allowed")
    tokens = re.findall(r"[A-Za-z_][A-Za-z_0-9$]*", code.casefold())
    if not tokens or tokens[0] not in {"select", "with"}:
        raise FinancialQueryError("only SELECT or read-only WITH queries are allowed")
    forbidden = sorted(_FORBIDDEN.intersection(tokens))
    if forbidden:
        raise FinancialQueryError(f"SQL operation is not allowed: {forbidden[0]}")
    if any(token.startswith("sqlite_") or token.startswith("pg_") for token in tokens):
        raise FinancialQueryError("catalog objects and functions are not allowed")
    # A WITH query names its own CTEs in FROM, and may declare their columns as
    # ``name (a, b) AS (…)`` — which looks exactly like a function call to the
    # scan below. So the CTE names are resolved first and excluded from both.
    ctes = {
        match.group(1).casefold()
        for match in re.finditer(
            r"(?:\bwith\s+(?:recursive\s+)?|,)\s*([A-Za-z_][A-Za-z_0-9$]*)\s*"
            r"(?:\([^)]*\)\s*)?as\s*\(",
            code,
            re.I,
        )
    }
    # A CTE may not take a curated relation's name. It would shadow the
    # relation — and it is the one case the authorizer cannot decide for itself,
    # because SQLite reports a CTE's name in the same argument as a view's (see
    # app/reporting.py::authorize).
    shadowed = sorted(ctes & reporting.CURATED_RELATIONS)
    if shadowed:
        raise FinancialQueryError(
            f"a query may not define a CTE named after a reporting relation: "
            f"{shadowed[0]}"
        )
    functions = {
        match.group(1).casefold()
        for match in re.finditer(r"\b([A-Za-z_][A-Za-z_0-9$]*)\s*\(", code)
    }
    unsafe = sorted(functions - reporting.SAFE_FUNCTIONS - _FUNCTION_LIKE_SQL - ctes)
    if unsafe:
        raise FinancialQueryError(f"SQL function is not allowed: {unsafe[0]}")
    # Every FROM/JOIN target must be a curated relation, and nothing may be
    # schema-qualified: the curated names are unqualified and unique, so a dot
    # before a relation can only be an attempt to reach around them.
    if re.search(r"\b(?:from|join)\s+[A-Za-z_][A-Za-z_0-9$]*\s*\.", code, re.I):
        raise FinancialQueryError("schema-qualified relations are not allowed")
    named = {
        match.group(1).casefold()
        for match in re.finditer(
            r"\b(?:from|join)\s+([A-Za-z_][A-Za-z_0-9$]*)", code, re.I
        )
    }
    unknown = sorted(named - reporting.CURATED_RELATIONS - ctes)
    if unknown:
        raise FinancialQueryError(
            f"relation is not part of the reporting surface: {unknown[0]}"
        )
    return statement


def _json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (dt.date, dt.datetime, dt.time)):
        return value.isoformat()
    if isinstance(value, bytes):
        raise FinancialQueryError("binary SQL values are not supported")
    if value is None or isinstance(value, (bool, float, int, str)):
        return value
    raise FinancialQueryError(f"unsupported SQL value type: {type(value).__name__}")


async def execute_financial_query(settings: Settings, sql: str) -> str:
    _METRICS.attempts += 1
    try:
        statement = validate_financial_sql(sql)
    except FinancialQueryError:
        _METRICS.rejected += 1
        raise
    async with _QUERY_SLOTS:
        _METRICS.active += 1
        try:
            result = await _execute_financial_query(settings, statement)
        except _FinancialQueryTimeout:
            _METRICS.timeouts += 1
            raise
        except FinancialQueryError:
            _METRICS.errors += 1
            raise
        else:
            _METRICS.completed += 1
            return result
        finally:
            _METRICS.active -= 1


def database_path(settings: Settings) -> Path | None:
    """The file the application's own URL names, or ``None`` for in-memory."""
    location = urlsplit(settings.database_url.strip()).path
    location = location[1:] if location.startswith("//") else location.lstrip("/")
    return None if location in {"", ":memory:"} else Path(location)


async def close_financial_query_pool() -> None:
    """Kept as the shutdown seam; there is no pool to close any more (#0304).

    The agent's connection is opened per query and closed with it, so shutdown
    has nothing to drain. The function stays because `app/main.py`'s lifespan and
    the test fixtures call it, and because a future connection cache would want
    exactly this hook.
    """
    return None


def financial_query_metrics() -> dict[str, int | bool]:
    """Return credential-free operational counters."""
    return {**asdict(_METRICS), "pool_initialized": False}


@dataclass(frozen=True, slots=True)
class FinancialQueryStatus:
    """Whether the SQL tool can run, and — when it cannot — why, in one string.

    The reason is what the Settings page shows and what boot logs: a deployment
    where the tool silently stopped working must not look identical to one where
    it was never configured.
    """

    available: bool
    reason: str | None


_NO_FILE_REASON = (
    "the application database is not a file, so the agent's read-only "
    "connection cannot be opened against it."
)

_MISSING_VIEWS_REASON = (
    "the curated reporting relations are missing from the application "
    "database — apply the migrations (see docs/database.md)."
)


async def financial_query_status(settings: Settings) -> FinancialQueryStatus:
    """Whether the curated surface can actually be read, right now."""
    return await asyncio.to_thread(_status, settings)


def _status(settings: Settings) -> FinancialQueryStatus:
    path = database_path(settings)
    if path is None:
        return FinancialQueryStatus(available=False, reason=_NO_FILE_REASON)
    try:
        connection = _open_reader(path)
    except sqlite3.Error:
        return FinancialQueryStatus(available=False, reason=_MISSING_VIEWS_REASON)
    try:
        # The same functions a query gets: a view that calls `local_today()`
        # fails to even compile without it, and "the views are missing" would
        # be the wrong diagnosis.
        reporting.register_functions(connection, today=clock.today)
        for relation in reporting.CURATED_VIEWS:
            connection.execute(f"SELECT * FROM {relation.name} LIMIT 0")
    except sqlite3.Error:
        return FinancialQueryStatus(available=False, reason=_MISSING_VIEWS_REASON)
    finally:
        connection.close()
    return FinancialQueryStatus(available=True, reason=None)


async def financial_query_available(settings: Settings) -> bool:
    """Whether the agent's SQL tool can run at all, with the reason discarded."""
    return (await financial_query_status(settings)).available


def _open_reader(path: Path) -> sqlite3.Connection:
    """A connection that cannot write, before the authorizer is even installed.

    ``mode=ro`` is an operating-system-level refusal: the file handle is
    read-only, so a write is impossible whatever the statement says. It is the
    outermost of the three layers; :func:`app.reporting.authorize` and
    ``PRAGMA query_only`` are the other two.
    """
    connection = sqlite3.connect(
        f"file:{path}?mode=ro", uri=True, timeout=LOCK_TIMEOUT_MS / 1000
    )
    connection.execute(f"PRAGMA busy_timeout = {LOCK_TIMEOUT_MS}")
    return connection


def _execute_sync(
    settings: Settings, sql: str, forecast_rows: list[tuple[Any, ...]]
) -> tuple[list[dict[str, str]], list[list[Any]]]:
    path = database_path(settings)
    if path is None:
        raise FinancialQueryError("read-only SQL access is not configured")
    connection = _open_reader(path)
    deadline = time.monotonic() + STATEMENT_TIMEOUT_MS / 1000
    timed_out = False

    def _abort_at_deadline() -> int:
        nonlocal timed_out
        if time.monotonic() < deadline:
            return 0
        timed_out = True
        return 1

    try:
        # Everything that has to happen *before* the connection is sealed: the
        # scratch database is attached and filled, the functions are registered,
        # and only then is writing turned off and the authorizer installed. The
        # model's statement runs against a connection it cannot change.
        connection.execute(f"ATTACH DATABASE ':memory:' AS {reporting.SCRATCH_SCHEMA}")
        reporting.materialize_forecast(connection, forecast_rows)
        reporting.register_functions(connection, today=clock.today)
        connection.execute("PRAGMA query_only = ON")
        connection.set_authorizer(reporting.authorize)
        connection.set_progress_handler(_abort_at_deadline, _PROGRESS_INSTRUCTIONS)

        cursor = connection.execute(sql)
        description = cursor.description or ()
        if len(description) > MAX_COLUMNS:
            raise FinancialQueryError(
                f"query returns more than {MAX_COLUMNS} columns; select fewer"
            )
        columns = [{"name": item[0], "type": "sqlite"} for item in description]
        rows: list[list[Any]] = []
        encoded_bytes = len(json.dumps(columns).encode())
        for record in cursor:
            if len(rows) >= MAX_ROWS:
                raise FinancialQueryError(
                    f"query exceeds {MAX_ROWS} rows; aggregate or narrow it"
                )
            row = [_json_value(value) for value in record]
            for value in row:
                if len(json.dumps(value, ensure_ascii=False).encode()) > MAX_CELL_BYTES:
                    raise FinancialQueryError(
                        f"query contains a cell larger than {MAX_CELL_BYTES} bytes"
                    )
            encoded_bytes += len(json.dumps(row, ensure_ascii=False).encode())
            if encoded_bytes > MAX_RESPONSE_BYTES:
                raise FinancialQueryError(
                    "query result is too large; aggregate or narrow it"
                )
            rows.append(row)
    except FinancialQueryError:
        raise
    except sqlite3.Error as exc:
        raise _sanitized(exc, timed_out=timed_out) from exc
    finally:
        connection.set_progress_handler(None, 0)
        connection.set_authorizer(None)
        connection.close()
    return columns, rows


_NOT_AUTHORIZED = re.compile(r"\bnot authorized\b|\bis prohibited\b", re.I)
_NO_SUCH_TABLE = re.compile(r"no such table:\s*([A-Za-z_][A-Za-z_0-9$]*)", re.I)
_NO_SUCH_COLUMN = re.compile(r"no such column:\s*([A-Za-z_.][A-Za-z_0-9$.]*)", re.I)


def _sanitized(exc: sqlite3.Error, *, timed_out: bool) -> FinancialQueryError:
    """Map a driver error to a model-safe one, never leaking a path or schema."""
    message = str(exc)
    if timed_out:
        return _FinancialQueryTimeout("read-only query timed out")
    if _NOT_AUTHORIZED.search(message):
        return FinancialQueryError(
            "the query reads something outside the reporting surface; use only "
            "the documented reporting relations and functions"
        )
    missing_table = _NO_SUCH_TABLE.search(message)
    if missing_table:
        return FinancialQueryError(
            f"relation {missing_table.group(1)!r} does not exist; use a "
            "documented reporting relation"
        )
    missing_column = _NO_SUCH_COLUMN.search(message)
    if missing_column:
        return FinancialQueryError(
            f"column {missing_column.group(1)!r} does not exist; use only the "
            "documented reporting columns"
        )
    return FinancialQueryError("read-only query failed")


async def _forecast_rows(settings: Settings, sql: str) -> list[tuple[Any, ...]]:
    """Project the forecast only when the statement actually reads it.

    The projection is `app/forecast_service.py::build_forecast` — the same
    function `read_forecast` calls — so the reporting answer and the app's
    answer cannot disagree. It is skipped entirely for the majority of queries,
    which never mention the relation.
    """
    if reporting.FORECAST_RELATION not in sql.casefold():
        return []
    from app.db import SessionFactory  # noqa: PLC0415 - avoids an import cycle
    from app.forecast_service import build_forecast  # noqa: PLC0415

    today = clock.today()
    start, end = reporting.forecast_span(today)
    async with SessionFactory() as session:
        response = await build_forecast(session, start, end)
    return reporting.forecast_rows(response, data_as_of=clock.now())


async def _execute_financial_query(settings: Settings, sql: str) -> str:
    started = time.monotonic()
    forecast_rows = await _forecast_rows(settings, sql)
    columns, rows = await asyncio.to_thread(_execute_sync, settings, sql, forecast_rows)
    payload: dict[str, Any] = {
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
        "complete": True,
        "elapsed_ms": round((time.monotonic() - started) * 1000),
    }
    estimated_bytes = len(json.dumps(payload, ensure_ascii=False).encode())
    explicit_limit = re.search(r"\blimit\s+([0-9]+)\b", _code_only(sql), re.IGNORECASE)
    if (
        len(rows) > RECOMMENDED_ROWS or estimated_bytes > RECOMMENDED_RESPONSE_BYTES
    ) and explicit_limit is None:
        payload = {
            "columns": columns,
            "rows": [],
            "row_count": len(rows),
            "response_bytes": estimated_bytes,
            "complete": False,
            "recommended_budget_exceeded": True,
            "recommended_rows": RECOMMENDED_ROWS,
            "recommended_response_bytes": RECOMMENDED_RESPONSE_BYTES,
            "guidance": (
                "Result rows were withheld from model context. Aggregate, group, or "
                "narrow in SQL; for a legitimate bounded detail request, use an "
                "explicit LIMIT within the hard 1000-row maximum."
            ),
            "elapsed_ms": round((time.monotonic() - started) * 1000),
        }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode()) > MAX_RESPONSE_BYTES:
        raise FinancialQueryError("query result is too large; aggregate or narrow it")
    return encoded
