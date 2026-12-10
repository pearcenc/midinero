"""The agent's curated read-only reporting surface (story #0304).

`query_financial_data` is the agent's dominant tool — 298 of 1,035 audited
production tool calls. On PostgreSQL its safety rested on a privilege boundary:
a second login, `midinero_ro`, holding `USAGE` on an `agent_reporting` schema,
`SELECT` on its `security_barrier` views and `EXECUTE` on one
`SECURITY DEFINER` function, **and nothing else**. Account identifiers, chat
messages, tool audits and memories were simply not granted.

SQLite has no roles, no grants and no schemas. This module is what replaces
them, and the replacement is three mechanisms rather than one:

1. **Curated views**, defined here and created by a migration. They are the only
   relations the model is told about, and each exposes derived columns rather
   than a table.
2. **An authorizer callback** on the agent's connection
   (:func:`authorize`). It is the closest analogue of a grant SQLite has: it
   fires per action *and per table*, and SQLite tells it which view — if any —
   a read is on behalf of. So a read of `ledger_entries` **through** a curated
   view is allowed and the identical read written by the model is refused. The
   allowlist is enumerated, so a table added later is refused by default.
3. **`PRAGMA query_only`** plus a read-only file handle, so a write is
   impossible at the connection even if the first two were wrong.

None of the three substitutes for another. `query_only` alone leaves every table
in the file readable — a far wider surface than `midinero_ro` ever had.

## Three contract changes the model can see

**The schema qualification is gone; the names carry the prefix instead.**
`agent_reporting.accounts` is `agent_reporting_accounts`. Attaching the file
under the alias `agent_reporting` was probed and rejected: it names the *whole*
database, so a curated view would have to be called `accounts`, `ledger_entries`
… and every one of those names is already the table it derives from. A prefix
keeps every relation name unique, keeps `agent_reporting` greppable, and makes
the validator's rule mechanical.

**Money is exact integer minor units, in a `_cents` column.** #0302 stores money
as scaled integers, and this surface exists so the model can do *exact*
arithmetic in SQL. Integers stay exact through `sum`, `-`, `*` and comparison
with no decimal type at all, which is strictly better than the `numeric` it
replaces. The unit is in every column name so it cannot be misread as dollars,
and `money(cents)` formats one for presentation — exactly, by integer division,
never through a float.

**`forecast(start_date, end_date)` is a relation, not a function.** SQLite has
no SQL-language functions and CPython's `sqlite3` exposes no way to register a
table-valued one. It is now `agent_reporting_forecast`, materialized per query
into a scratch database **from `app/forecast_service.py::build_forecast`** —
the same function `read_forecast` calls. That kills the twin the old SQL body
was: `docs/architecture.md` already warned that the reporting schema was a
second implementation of `app/forecast.py` "to be changed in lockstep", and
migration `0023` and bug #0163 are what that cost. There is now one
implementation.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.autolabel import payee_key
from app.money import MONEY_SCALE, to_minor_units
from app.recurring import pending_after_elapsed

#: Every curated relation's name begins with this, and the validator requires it
#: of every FROM/JOIN target. It is what `agent_reporting.` used to be.
RELATION_PREFIX = "agent_reporting_"

#: The projected-forecast relation, materialized per query rather than stored.
FORECAST_RELATION = f"{RELATION_PREFIX}forecast"

#: The scratch database the forecast is materialized into. Attached before the
#: connection is made read-only, so the model can neither write nor detach it.
SCRATCH_SCHEMA = "agent_scratch"

#: The inclusive span `forecast()` accepted, kept as the horizon the relation is
#: materialized over. `_validate_forecast_span` refused anything wider.
MAX_FORECAST_SPAN_DAYS = 3_660

#: How far back the materialized forecast reaches. The projection starts at
#: today; a past start only ever widened the daily-balance rows, and a year is
#: more than any documented question has asked for.
FORECAST_PAST_DAYS = 365


@dataclass(frozen=True, slots=True)
class CuratedRelation:
    """One relation the model may read, and the SQL that defines it."""

    name: str
    sql: str


def _view(name: str, body: str) -> CuratedRelation:
    relation = f"{RELATION_PREFIX}{name}"
    return CuratedRelation(relation, f"CREATE VIEW {relation} AS\n{body.strip()}\n")


# ---- the curated relations --------------------------------------------------
#
# Each is the same contract the PostgreSQL view carried, with `::text` casts
# dropped (SQLite stores the enum's text already), `LATERAL` rewritten as
# correlated subqueries, `array_agg` as `json_group_array`, and money renamed to
# say its unit.

_ACCOUNTS = _view(
    "accounts",
    """
    SELECT a.id AS account_id,
           a.name AS account_name,
           a.kind AS account_kind,
           a.institution_name,
           a.opening_balance AS opening_balance_cents,
           a.opening_balance + COALESCE(
               (SELECT sum(e.amount) FROM ledger_entries e
                WHERE e.account_id = a.id), 0
           ) AS current_balance_cents,
           a.statement_close_day,
           a.payment_due_day,
           a.statement_balance AS statement_balance_cents,
           a.statement_balance_asof,
           a.credit_limit AS credit_limit_cents,
           a.interest_rate AS interest_rate_micros,
           -- Derivations, twinned with app/heloc.py and reconciled by a test.
           -- NULL on every non-HELOC kind. Exact: minor units are integers, so
           -- max(0, -balance) needs no rounding at all.
           CASE WHEN a.kind = 'heloc' THEN
               max(0, -(a.opening_balance + COALESCE(
                   (SELECT sum(e.amount) FROM ledger_entries e
                    WHERE e.account_id = a.id), 0)))
           END AS amount_owed_cents,
           CASE WHEN a.kind = 'heloc' AND a.credit_limit IS NOT NULL THEN
               a.credit_limit - max(0, -(a.opening_balance + COALESCE(
                   (SELECT sum(e.amount) FROM ledger_entries e
                    WHERE e.account_id = a.id), 0)))
           END AS available_credit_cents,
           CASE WHEN a.kind = 'heloc'
                     AND a.credit_limit IS NOT NULL
                     AND a.credit_limit <> 0 THEN
               -- Three decimal places, carried as integer thousandths so the
               -- percentage is exact too.
               (max(0, -(a.opening_balance + COALESCE(
                   (SELECT sum(e.amount) FROM ledger_entries e
                    WHERE e.account_id = a.id), 0))) * 100000
                + a.credit_limit / 2) / a.credit_limit
           END AS utilization_millipercent
    FROM accounts a
    """,
)

_HELOC_SNAPSHOTS = _view(
    "heloc_snapshots",
    """
    SELECT s.id AS heloc_snapshot_id,
           s.account_id,
           a.name AS account_name,
           s.as_of,
           s.amount_due AS amount_due_cents,
           s.next_due_date,
           s.payoff_amount AS payoff_amount_cents,
           s.payoff_through_date,
           s.interest_ytd AS interest_ytd_cents,
           s.interest_prior_year AS interest_prior_year_cents,
           s.late_fees AS late_fees_cents,
           (s.id = first_value(s.id) OVER (
               PARTITION BY s.account_id ORDER BY s.as_of DESC, s.id DESC
           )) AS is_latest
    FROM heloc_snapshots s
    JOIN accounts a ON a.id = s.account_id
    """,
)

_LABELS = _view(
    "labels",
    """
    SELECT l.id AS label_id, l.name AS label_name, l.color,
           (SELECT count(*) FROM ledger_entries e WHERE e.label_id = l.id)
               AS ledger_entry_count,
           (SELECT count(*) FROM recurring_items r WHERE r.label_id = l.id)
               AS recurring_item_count
    FROM labels l
    """,
)

_LEDGER_ENTRIES = _view(
    "ledger_entries",
    """
    SELECT e.id AS ledger_entry_id,
           e.label_id,
           lb.name AS label_name,
           e.account_id,
           a.name AS account_name,
           a.kind AS account_kind,
           e.date,
           e.amount AS amount_cents,
           e.payee,
           e.memo,
           e.kind AS entry_kind,
           e.source AS entry_source,
           a.opening_balance + sum(e.amount) OVER (
               PARTITION BY e.account_id ORDER BY e.date, e.id
               ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
           ) AS running_balance_cents,
           tr.id AS transfer_id,
           CASE WHEN tr.from_entry_id = e.id THEN 'from'
                WHEN tr.to_entry_id = e.id THEN 'to' END AS transfer_direction
    FROM ledger_entries e
    LEFT JOIN labels lb ON lb.id = e.label_id
    JOIN accounts a ON a.id = e.account_id
    LEFT JOIN transfers tr
      ON tr.from_entry_id = e.id OR tr.to_entry_id = e.id
    """,
)

_PAYEES = _view(
    "payees",
    """
    SELECT p.id AS payee_id,
           p.name AS payee,
           (SELECT count(*) FROM recurring_items r WHERE r.payee_id = p.id)
               AS recurring_item_count
    FROM payees p
    """,
)

_RECURRING_ITEMS = _view(
    "recurring_items",
    """
    SELECT r.id AS recurring_item_id,
           r.label_id,
           lb.name AS label_name,
           r.kind AS recurring_kind,
           r.budget_only,
           r.payee_id,
           r.account_id,
           r.to_account_id,
           a.name AS account_name,
           COALESCE(p.name, 'Transfer') AS payee,
           CASE WHEN r.kind = 'bill' THEN -r.amount ELSE r.amount END
               AS signed_amount_cents,
           r.frequency,
           CASE r.frequency
             WHEN 'once' THEN 'Only once'
             WHEN 'daily' THEN 'Daily'
             WHEN 'weekly' THEN 'Weekly'
             WHEN 'biweekly' THEN 'Every other week'
             WHEN 'semimonthly' THEN 'Twice a month'
             WHEN 'monthly' THEN 'Monthly'
             WHEN 'bimonthly' THEN 'Every other month'
             WHEN 'quarterly' THEN 'Every three months'
             WHEN 'every4months' THEN 'Every 4 months'
             WHEN 'semiannual' THEN 'Twice a year'
             WHEN 'every6months' THEN 'Every 6 months'
             WHEN 'yearly' THEN 'Yearly'
           END AS frequency_label,
           COALESCE(effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day), r.next_date) AS next_date,
           effective_remaining(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day) AS remaining_count,
           r.memo,
           r.active,
           effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day) AS due_date,
           CASE WHEN effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day) IS NOT NULL THEN pending.status END AS occurrence_status,
           -- A pending occurrence records no amount; it is due at its
           -- override, else the series amount (#0318).
           CASE WHEN effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day) IS NOT NULL THEN COALESCE(
               (SELECT ov.amount FROM recurring_occurrence_overrides ov
                WHERE ov.item_id = r.id AND ov.due_date = effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day)),
               r.amount
           ) END AS scheduled_amount_cents,
           CASE WHEN effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day) < local_today()
                THEN julianday(local_today()) - julianday(effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day))
                ELSE 0 END AS overdue_days,
           (SELECT max(e.date)
            FROM recurring_occurrences o
            JOIN ledger_entries e ON e.id = o.ledger_entry_id
            WHERE o.item_id = r.id AND o.status = 'entered') AS last_posted,
           CASE WHEN effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day) >= local_today() THEN 'active'
                ELSE 'never used' END AS liveness,
           -- Whether the pending occurrence has its own amount (#0322).
           EXISTS (SELECT 1 FROM recurring_occurrence_overrides ov
                   WHERE ov.item_id = r.id AND ov.due_date = effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day))
               AS next_amount_overridden
    FROM recurring_items r
    LEFT JOIN labels lb ON lb.id = r.label_id
    JOIN accounts a ON a.id = r.account_id
    LEFT JOIN payees p ON p.id = r.payee_id
    LEFT JOIN recurring_occurrences pending
      ON pending.id = (
          SELECT o.id FROM recurring_occurrences o
          WHERE o.item_id = r.id AND o.status = 'pending'
          ORDER BY o.seq LIMIT 1
      )
    """,
)

_RECURRING_OCCURRENCES = _view(
    "recurring_occurrences",
    """
    SELECT o.id AS occurrence_id,
           o.item_id AS recurring_item_id,
           o.seq,
           o.due_date,
           -- Recorded once resolved; while pending, the override else the
           -- series amount (#0318).
           (CASE WHEN r.kind = 'bill' THEN -1 ELSE 1 END) * COALESCE(
               o.scheduled_amount,
               (SELECT ov.amount FROM recurring_occurrence_overrides ov
                WHERE ov.item_id = o.item_id AND ov.due_date = o.due_date),
               r.amount
           ) AS signed_amount_cents,
           CASE WHEN r.budget_only AND r.active AND o.status = 'pending'
                     AND o.due_date < local_today() THEN 'dismissed'
                ELSE o.status END AS occurrence_status,
           o.ledger_entry_id,
           r.account_id,
           a.name AS account_name,
           p.name AS payee
    FROM recurring_occurrences o
    JOIN recurring_items r ON r.id = o.item_id
    JOIN accounts a ON a.id = r.account_id
    LEFT JOIN payees p ON p.id = r.payee_id
    """,
)

_RECURRING_AMOUNT_OVERRIDES = _view(
    "recurring_amount_overrides",
    """
    SELECT ov.item_id AS recurring_item_id,
           r.kind AS recurring_kind,
           ov.due_date,
           CASE WHEN r.kind = 'bill' THEN -ov.amount ELSE ov.amount END
               AS signed_amount_cents,
           CASE WHEN r.kind = 'bill' THEN -r.amount ELSE r.amount END
               AS series_signed_amount_cents,
           r.account_id,
           a.name AS account_name,
           p.name AS payee
    FROM recurring_occurrence_overrides ov
    JOIN recurring_items r ON r.id = ov.item_id
    JOIN accounts a ON a.id = r.account_id
    LEFT JOIN payees p ON p.id = r.payee_id
    """,
)

_IMPORT_BATCHES = _view(
    "import_batches",
    """
    SELECT b.id AS import_batch_id,
           b.source AS import_source,
           b.completed_at,
           count(DISTINCT i.account_id) AS account_count,
           sum(i.inserted_count) AS inserted_entry_count,
           sum(i.skipped_count) AS skipped_entry_count
    FROM import_batches b
    JOIN imports i ON i.batch_id = b.id
    GROUP BY b.id
    """,
)

_LATEST_IMPORT_ENTRIES = _view(
    "latest_import_entries",
    """
    SELECT e.id AS ledger_entry_id,
           b.id AS import_batch_id,
           b.source AS import_source,
           b.completed_at,
           e.account_id,
           a.name AS account_name,
           e.date,
           e.amount AS amount_cents,
           e.payee,
           payee_key(e.payee) AS payee_key,
           e.memo,
           e.kind AS entry_kind,
           e.source AS entry_source,
           (tr.id IS NOT NULL OR e.kind = 'transfer') AS is_transfer,
           (e.amount >= 0) AS is_deposit,
           e.label_id,
           lb.name AS label_name
    FROM (
        SELECT b2.id
        FROM import_batches b2
        JOIN imports i2 ON i2.batch_id = b2.id
        GROUP BY b2.id, b2.completed_at
        HAVING sum(i2.inserted_count) > 0
        ORDER BY b2.completed_at DESC, b2.id DESC
        LIMIT 1
    ) latest
    JOIN import_batches b ON b.id = latest.id
    JOIN imports i ON i.batch_id = b.id
    JOIN ledger_entries e ON e.import_id = i.id
    LEFT JOIN labels lb ON lb.id = e.label_id
    JOIN accounts a ON a.id = e.account_id
    LEFT JOIN transfers tr
      ON tr.from_entry_id = e.id OR tr.to_entry_id = e.id
    """,
)

# Nested subqueries retain curated-view attribution at the authorizer (#0347).
_LATEST_IMPORT_TARGETS_SQL = f"""
    SELECT payee_key, min(payee) AS payee,
           json_group_array(ledger_entry_id) AS entry_ids,
           count(*) AS entry_count, sum(amount_cents) AS total_amount_cents
    FROM {RELATION_PREFIX}latest_import_entries
    WHERE NOT is_transfer AND NOT is_deposit AND label_id IS NULL
    GROUP BY payee_key
"""
_LATEST_IMPORT_HISTORY_SQL = f"""
    SELECT t.payee_key, e.id AS ledger_entry_id, e.label_id
    FROM ({_LATEST_IMPORT_TARGETS_SQL}) t
    JOIN ledger_entries e ON payee_key(e.payee) = t.payee_key
    WHERE e.label_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM {RELATION_PREFIX}latest_import_entries lie
        WHERE lie.ledger_entry_id = e.id
    )
"""
_LATEST_IMPORT_LABEL_EVIDENCE = _view(
    "latest_import_label_evidence",
    f"""
    SELECT t.payee_key, t.payee, t.entry_ids, t.entry_count, t.total_amount_cents,
           COALESCE(h.historical_entry_count, 0) AS historical_entry_count,
           COALESCE(h.distinct_label_count, 0) AS distinct_label_count,
           CASE WHEN h.historical_entry_count IS NULL THEN 'unseen'
                WHEN h.distinct_label_count = 1 THEN 'consistent'
                ELSE 'conflicting' END AS evidence_status,
           CASE WHEN h.distinct_label_count = 1 THEN h.label_id END
               AS consistent_label_id,
           CASE WHEN h.distinct_label_count = 1 THEN lb.name END
               AS consistent_label_name
    FROM ({_LATEST_IMPORT_TARGETS_SQL}) t
    LEFT JOIN (
        SELECT payee_key, count(*) AS historical_entry_count,
               count(DISTINCT label_id) AS distinct_label_count,
               min(label_id) AS label_id
        FROM ({_LATEST_IMPORT_HISTORY_SQL}) history GROUP BY payee_key
    ) h ON h.payee_key = t.payee_key
    LEFT JOIN labels lb ON lb.id = h.label_id
    """,
)

CURATED_VIEWS: tuple[CuratedRelation, ...] = (
    _ACCOUNTS,
    _HELOC_SNAPSHOTS,
    _LABELS,
    _LEDGER_ENTRIES,
    _PAYEES,
    _RECURRING_ITEMS,
    _RECURRING_OCCURRENCES,
    _RECURRING_AMOUNT_OVERRIDES,
    _IMPORT_BATCHES,
    _LATEST_IMPORT_ENTRIES,
    _LATEST_IMPORT_LABEL_EVIDENCE,
)

#: Every relation the model may name. The validator checks a FROM/JOIN target
#: against this, and the authorizer checks every read against it — two
#: independent gates over one list.
CURATED_RELATIONS: frozenset[str] = frozenset(
    [relation.name for relation in CURATED_VIEWS] + [FORECAST_RELATION]
)

#: The base tables the curated views are defined over. SQLite's query planner
#: flattens a view into the statement that reads it, and the flattened
#: "does this table have rows" read arrives with **no view attribution** — so
#: these have to be allowed for an ordinary ``count(*)`` over a curated view to
#: work at all. They are allowed *only* for that shape (see :func:`authorize`),
#: never for a column read, and `tests/test_reporting.py` derives this set from
#: the views themselves so it cannot drift from them.
VIEW_SOURCE_TABLES: frozenset[str] = frozenset(
    {
        "accounts",
        "heloc_snapshots",
        "import_batches",
        "imports",
        "ledger_entries",
        "payees",
        "recurring_items",
        "recurring_occurrence_overrides",
        "recurring_occurrences",
        "labels",
        "transfers",
    }
)


def schema_tables() -> frozenset[str]:
    """Every table in the application schema, for the authorizer's CTE rule.

    A CTE's working table and a direct base-table row-count both arrive with no
    database name; the only thing that tells them apart is whether the name is a
    real table. Imported lazily so this module stays importable from
    ``app/columns.py``, which ``app/models.py`` imports.
    """
    from app import models  # noqa: F401, PLC0415 - importing populates the metadata
    from app.db import Base  # noqa: PLC0415

    return frozenset(Base.metadata.tables)


#: The columns of the materialized forecast, in order. Mirrors what
#: `forecast(start_date, end_date)` returned, with money in minor units.
FORECAST_COLUMNS: tuple[tuple[str, str], ...] = (
    ("record_type", "TEXT"),
    ("item_id", "INTEGER"),
    ("kind", "TEXT"),
    ("due_date", "TEXT"),
    ("projection_date", "TEXT"),
    ("amount_cents", "INTEGER"),
    ("payee", "TEXT"),
    ("account_id", "INTEGER"),
    ("account_name", "TEXT"),
    ("current_balance_cents", "INTEGER"),
    ("balance_cents", "INTEGER"),
    ("data_as_of", "TEXT"),
)


def create_views_sql() -> tuple[str, ...]:
    """The current schema's reporting DDL; old revisions use frozen DDL."""
    return tuple(relation.sql for relation in CURATED_VIEWS)


def drop_views_sql() -> tuple[str, ...]:
    """Every `DROP VIEW`, newest first, for the migration's downgrade."""
    return tuple(
        f"DROP VIEW IF EXISTS {relation.name}" for relation in reversed(CURATED_VIEWS)
    )


def forecast_table_sql(schema: str = SCRATCH_SCHEMA) -> str:
    """The scratch table the projected forecast is materialized into."""
    columns = ", ".join(f"{name} {kind}" for name, kind in FORECAST_COLUMNS)
    return f"CREATE TABLE {schema}.{FORECAST_RELATION} ({columns})"


# ---- functions the model may call -------------------------------------------


def money(cents: Any) -> str | None:
    """An exact decimal string for a minor-unit amount — never a float.

    ``money(-1250)`` is ``'-12.50'``. Division is integer division on the
    magnitude, so no value is ever rounded or widened.
    """
    if cents is None:
        return None
    minor = int(cents)
    sign = "-" if minor < 0 else ""
    magnitude = abs(minor)
    unit = 10**MONEY_SCALE
    return f"{sign}{magnitude // unit}.{magnitude % unit:0{MONEY_SCALE}d}"


def to_cents(value: Decimal | str | int) -> int:
    """The minor-unit integer a decimal amount is stored as."""
    return to_minor_units(Decimal(str(value)), MONEY_SCALE)


#: Scalar and aggregate functions the model may call. SQLite refuses anything
#: else at the authorizer, which is stricter than the old token allowlist: a
#: function spelled in a way the validator's tokeniser missed is still refused
#: by the database.
SAFE_FUNCTIONS: frozenset[str] = frozenset(
    {
        # registered here
        "local_today",
        "money",
        "payee_key",
        "effective_due",
        "effective_remaining",
        # aggregates
        "avg",
        "count",
        "group_concat",
        "json_group_array",
        "max",
        "min",
        "sum",
        "total",
        # scalar
        "abs",
        "cast",
        "coalesce",
        "current_timestamp",
        "date",
        "datetime",
        "format",
        "iif",
        "instr",
        "like",
        "glob",
        "json_array",
        "json_array_length",
        "json_extract",
        "julianday",
        "length",
        "lower",
        "ltrim",
        "nullif",
        "printf",
        "replace",
        "round",
        "rtrim",
        "strftime",
        "substr",
        "substring",
        "trim",
        "unixepoch",
        "upper",
        # window
        "cume_dist",
        "dense_rank",
        "first_value",
        "lag",
        "last_value",
        "lead",
        "nth_value",
        "ntile",
        "percent_rank",
        "rank",
        "row_number",
    }
)


def register_functions(
    connection: sqlite3.Connection, *, today: Callable[[], dt.date]
) -> None:
    """Install the functions the curated views and the model may call.

    Every connection that touches a curated view needs these, including the
    application's own — a view that calls ``local_today()`` does not even
    compile without it — which is why :func:`app.db.apply_connect_pragmas`
    registers them too.

    ``local_today`` is the app's single date basis (bug #0190). It is a callable
    rather than a value so a connection opened once still answers with today's
    date tomorrow, and so this module stays free of the settings snapshot.
    ``payee_key`` is the pure normalizer from :mod:`app.autolabel`, registered
    directly so latest-import evidence uses one normalization rule.
    """

    def state(
        budget_only: int,
        active: int,
        seed: str | None,
        key: str,
        remaining: int | None,
        anchor: int | None,
    ) -> tuple[dt.date | None, int | None]:
        due = dt.date.fromisoformat(seed) if seed is not None else None
        if budget_only and active:
            return pending_after_elapsed(due, key, remaining, today(), anchor)
        return due, remaining

    def effective_due(*args: Any) -> str | None:
        due, _ = state(*args)
        return due.isoformat() if due is not None else None

    def effective_remaining(*args: Any) -> int | None:
        return state(*args)[1]

    connection.create_function("effective_due", 6, effective_due)
    connection.create_function("effective_remaining", 6, effective_remaining)
    connection.create_function("local_today", 0, lambda: today().isoformat())
    connection.create_function("money", 1, money, deterministic=True)
    connection.create_function("payee_key", 1, _payee_key_sql, deterministic=True)


def _payee_key_sql(payee: Any) -> str | None:
    return None if payee is None else payee_key(str(payee))


# ---- the authorizer: what replaced the role and the grants ------------------


def authorize(
    action: int,
    arg1: str | None,
    arg2: str | None,
    database: str | None,
    view: str | None,
) -> int:
    """SQLite's per-action, per-table analogue of a `GRANT`.

    Allowed, and nothing else:

    * ``SQLITE_SELECT`` and ``SQLITE_RECURSIVE`` — the statement shape the
      validator already restricted, and a recursive CTE reading its own working
      table.
    * ``SQLITE_FUNCTION`` for a name in :data:`SAFE_FUNCTIONS`.
    * ``SQLITE_READ`` of a **curated relation**; of any table *on behalf of* a
      curated view (SQLite passes the view's name as the fifth argument, which
      is what makes "readable through the view, not directly" expressible); of a
      CTE's own result, which names no database and no table; and the one
      flattening case below.

    Everything else is denied, including every write action, ``ATTACH``,
    ``DETACH``, ``PRAGMA``, and any read of a table the allowlist does not name
    — so a table added to the schema later is refused by default, which is the
    property `midinero_ro`'s grants had.

    **The flattening case, stated plainly because it is the one concession.**
    SQLite's planner folds a view into the statement that selects from it, and
    the resulting "does this table have any rows" read — a read with an *empty
    column name* — arrives with no view attribution. Without allowing it,
    ``SELECT count(*) FROM agent_reporting_accounts`` would be refused. So a
    no-column read of a table in :data:`VIEW_SOURCE_TABLES` is allowed. What
    that can expose is a **row count of a table the curated views already
    expose every row of**, and nothing else: a column read still needs
    attribution, and no table outside that set is ever allowed. The tables that
    matter — `chat_messages`, `chat_tool_calls`, `memories`,
    `account_identifiers` — are not view sources, so every branch here refuses
    them.

    **One case this cannot decide alone, and who does.** SQLite reports a CTE's
    name in the same slot as a view's, so a CTE *named exactly like a curated
    relation* would look like that relation reading its own source. Nothing in
    the callback can tell them apart. `app/sql_query.py::validate_financial_sql`
    refuses such a CTE name outright — it would shadow the relation and confuse
    the model even if it were harmless — and that is the one place where the two
    layers are not fully independent. It is written down rather than left for
    somebody to rediscover.
    """
    if action in {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE}:
        # SQLITE_RECURSIVE is a recursive CTE reading its own working table,
        # which holds only what the statement already computed. It reaches no
        # stored data, so denying it would only refuse `WITH RECURSIVE`.
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION:
        name = (arg2 or "").casefold()
        return sqlite3.SQLITE_OK if name in SAFE_FUNCTIONS else sqlite3.SQLITE_DENY
    if action != sqlite3.SQLITE_READ:
        return sqlite3.SQLITE_DENY
    if arg1 in CURATED_RELATIONS or view in CURATED_RELATIONS:
        return sqlite3.SQLITE_OK
    if database is None:
        # No database *and* not a real table: a CTE's own result. A direct
        # `count(*)` on a base table looks identical apart from naming one.
        return sqlite3.SQLITE_DENY if arg1 in schema_tables() else sqlite3.SQLITE_OK
    if not arg2 and arg1 in VIEW_SOURCE_TABLES:
        return sqlite3.SQLITE_OK  # the flattening case above
    return sqlite3.SQLITE_DENY


# ---- the forecast, materialized from the Python projection ------------------


def forecast_span(today: dt.date) -> tuple[dt.date, dt.date]:
    """The window the forecast relation is materialized over.

    `_validate_forecast_span` refused a span wider than
    :data:`MAX_FORECAST_SPAN_DAYS`; the relation is materialized over exactly
    that horizon, so the bound still bounds it and the model simply filters
    ``due_date`` inside it.
    """
    return (
        today - dt.timedelta(days=FORECAST_PAST_DAYS),
        today + dt.timedelta(days=MAX_FORECAST_SPAN_DAYS - 1),
    )


def forecast_rows(response: Any, *, data_as_of: dt.datetime) -> list[tuple[Any, ...]]:
    """Flatten a :class:`app.schemas.ForecastResponse` into relation rows.

    The shape is what `forecast(start_date, end_date)` returned: transaction
    rows and per-account daily-balance rows in one relation, told apart by
    ``record_type``, every row carrying the same ``data_as_of``.
    """
    stamp = data_as_of.isoformat()
    rows: list[tuple[Any, ...]] = []
    for item in response.transactions:
        rows.append(
            (
                "transaction",
                item.item_id,
                item.kind,
                item.due_date.isoformat(),
                item.projection_date.isoformat(),
                to_cents(item.amount),
                item.payee,
                item.account_id,
                item.account_name,
                None,
                None,
                stamp,
            )
        )
    for series in response.accounts:
        for point in series.daily:
            rows.append(
                (
                    "daily_balance",
                    None,
                    None,
                    point.date.isoformat(),
                    point.date.isoformat(),
                    None,
                    None,
                    series.account_id,
                    series.account_name,
                    to_cents(series.current_balance),
                    to_cents(point.balance),
                    stamp,
                )
            )
    return rows


def materialize_forecast(
    connection: sqlite3.Connection, rows: Iterable[Sequence[Any]]
) -> None:
    """Create and fill the scratch forecast relation. Before ``query_only``."""
    connection.execute(forecast_table_sql())
    placeholders = ", ".join("?" * len(FORECAST_COLUMNS))
    connection.executemany(
        f"INSERT INTO {SCRATCH_SCHEMA}.{FORECAST_RELATION} VALUES ({placeholders})",
        rows,
    )
