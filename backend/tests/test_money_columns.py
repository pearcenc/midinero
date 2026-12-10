"""Every money column in the schema is exact (story #0302).

`tests/test_columns.py` proves the type. This file proves the *schema uses it*,
by reading the declared type back out of a real SQLite database rather than out
of the model source — so a money column added later fails the gate instead of
being remembered.

It is written here and inert until **#0303** wires
:class:`app.columns.Money` into ``app/models.py``, which is the story that
squashes the schema. Nothing is skipped by hand: the gate discovers money
columns from the metadata, so it starts enforcing the moment there is one.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, func, select

from app.columns import Money
from app.models import Base, EntryKind, EntrySource

#: Every ``Money`` column in the application's schema, as ``(table, column)``.
MONEY_COLUMNS = sorted(
    (table.name, column.name)
    for table in Base.metadata.sorted_tables
    for column in table.columns
    if isinstance(column.type, Money)
)

pytestmark = pytest.mark.skipif(
    not MONEY_COLUMNS,
    reason=(
        "no app/models.py column is declared Money yet — #0303 wires the type "
        "in when it squashes the schema, and this gate enforces from then on"
    ),
)


def test_every_money_column_is_an_integer_in_the_database() -> None:
    """Read back from SQLite, not from the model: affinity is what bites."""
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        declared = {
            (table, column): connection.exec_driver_sql(
                f"SELECT type FROM pragma_table_info('{table}') WHERE name = '{column}'"
            ).scalar_one()
            for table, column in MONEY_COLUMNS
        }
    wrong = {key: value for key, value in declared.items() if value != "INTEGER"}
    assert wrong == {}, wrong


def test_the_full_ledger_sums_exactly_in_sql() -> None:
    """The measurement from the issue, against the real schema.

    9,303 two-decimal amounts is the real ledger's size, and the issue recorded
    that a ``NUMERIC`` column summed them correctly on SQLite — with the
    correctness resting on a double having digits to spare. This asserts
    equality with the Python sum, not closeness, through the actual
    ``ledger_entries.amount`` column.
    """
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    ledger = Base.metadata.tables["ledger_entries"]
    accounts = Base.metadata.tables["accounts"]

    amounts = [
        Decimal(-1) ** index * (Decimal(index) / 100 + Decimal("37.41"))
        for index in range(9_303)
    ]
    with engine.begin() as connection:
        account_id = connection.execute(
            accounts.insert()
            .values(name="Sum check", kind="checking", opening_balance=Decimal("0"))
            .returning(accounts.c.id)
        ).scalar_one()
        connection.execute(
            ledger.insert(),
            [
                {
                    "account_id": account_id,
                    "date": date(2026, 1, 1),
                    "amount": value,
                    "payee": "n/a",
                    "kind": (EntryKind.WITHDRAWAL if value < 0 else EntryKind.DEPOSIT),
                    "source": EntrySource.MANUAL,
                }
                for value in amounts
            ],
        )
        in_sql = connection.execute(select(func.sum(ledger.c.amount))).scalar_one()
    assert in_sql == sum(amounts)
