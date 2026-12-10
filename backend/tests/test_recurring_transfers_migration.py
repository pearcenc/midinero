"""Incremental transfer destination migration preserves financial history (#0387)."""

import sqlite3
from pathlib import Path

import pytest
from test_migrations import _alembic


def test_transfer_destination_defaults_and_constraints(tmp_path: Path):
    database = tmp_path / "transfer.test.db"
    _alembic(database, "upgrade", "0018_budget_only")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO accounts(id,name,kind,opening_balance) VALUES(1,'Synthetic checking','checking',10000),(2,'Synthetic savings','savings',20000)"
        )
        connection.execute("INSERT INTO payees(id,name) VALUES(1,'Synthetic transfer')")
        connection.execute(
            "INSERT INTO recurring_items(id,kind,payee_id,account_id,amount,frequency,next_date) VALUES(1,'bill',1,1,1234,'monthly','2026-01-31')"
        )
        connection.execute(
            "INSERT INTO recurring_occurrences(id,item_id,seq,due_date,status) VALUES(1,1,0,'2026-01-31','pending')"
        )
        before = connection.execute("SELECT * FROM recurring_items").fetchall()
        cols = [
            row[1] for row in connection.execute("PRAGMA table_info(recurring_items)")
        ]
    _alembic(database, "upgrade", "head")
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        assert (
            connection.execute(
                f"SELECT {','.join(cols)} FROM recurring_items"
            ).fetchall()
            == before
        )
        assert connection.execute(
            "SELECT to_account_id FROM recurring_items"
        ).fetchone() == (None,)
        for destination in (1, 999):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(
                    "UPDATE recurring_items SET to_account_id=?", (destination,)
                )
        connection.execute("UPDATE recurring_items SET to_account_id=2")
        for sql in (
            "UPDATE recurring_items SET budget_only=1",
            "UPDATE recurring_items SET kind='deposit'",
            "DELETE FROM accounts WHERE id=2",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(sql)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
