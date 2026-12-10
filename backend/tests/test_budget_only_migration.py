"""Populated, incremental allowance storage qualification (#0380)."""

import sqlite3
from pathlib import Path

import pytest
from test_migrations import _alembic


def test_budget_only_defaults_preserve_existing_money_and_resolved_history(
    tmp_path: Path,
):
    database = tmp_path / "budget-only.test.db"
    _alembic(database, "upgrade", "0017_single_labels")
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute(
            "INSERT INTO accounts(id,name,kind,opening_balance) VALUES(1,'Synthetic','checking',12345)"
        )
        connection.execute(
            "INSERT INTO payees(id,name) VALUES(1,'Synthetic allowance')"
        )
        connection.execute("INSERT INTO labels(id,name) VALUES(1,'Household')")
        for identity, kind in [(1, "bill"), (2, "deposit")]:
            connection.execute(
                "INSERT INTO recurring_items(id,kind,payee_id,account_id,amount,frequency,next_date,remaining_count,label_id,anchor_day) "
                "VALUES(?,?,1,1,10000,'monthly','2026-02-28',3,1,31)",
                (identity, kind),
            )
        connection.execute(
            "INSERT INTO ledger_entries(id,account_id,date,amount,payee,kind,source,label_id) VALUES(1,1,'2026-01-31',-10000,'Synthetic','withdrawal','manual',1)"
        )
        connection.execute(
            "INSERT INTO recurring_occurrences(id,item_id,seq,due_date,scheduled_amount,status,ledger_entry_id) VALUES(1,1,0,'2026-01-31',10000,'entered',1)"
        )
        connection.execute(
            "INSERT INTO recurring_occurrences(id,item_id,seq,due_date,status) VALUES(2,1,1,'2026-02-28','pending')"
        )
        connection.execute(
            "INSERT INTO recurring_occurrence_overrides(item_id,due_date,amount) VALUES(1,'2026-02-28',12500)"
        )
        connection.execute(
            "INSERT INTO ledger_occurrence_links(id,ledger_entry_id,occurrence_id,source,status) VALUES(1,1,1,'manual','accepted')"
        )
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'memories_fts%' AND name NOT IN ('alembic_version', 'application_settings') AND name NOT LIKE 'amazon_%' AND name NOT LIKE 'purchase_classification_%'"
            )
        ]
        before = {
            table: connection.execute(
                f"SELECT * FROM {table} ORDER BY rowid"
            ).fetchall()
            for table in tables
        }
        columns = {
            table: [row[1] for row in connection.execute(f"PRAGMA table_info({table})")]
            for table in tables
        }
    _alembic(database, "upgrade", "head")
    with sqlite3.connect(database) as connection:
        for table, rows in before.items():
            projection = ",".join(columns[table])
            assert (
                connection.execute(
                    f"SELECT {projection} FROM {table} ORDER BY rowid"
                ).fetchall()
                == rows
            )
        assert connection.execute(
            "SELECT budget_only FROM recurring_items ORDER BY id"
        ).fetchall() == [(0,), (0,)]
        connection.execute("UPDATE recurring_items SET budget_only=1 WHERE id=1")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("UPDATE recurring_items SET budget_only=1 WHERE id=2")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("UPDATE recurring_items SET kind='deposit' WHERE id=1")
        connection.execute(
            "UPDATE recurring_occurrences SET status='dismissed',scheduled_amount=12500 WHERE id=2"
        )
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
