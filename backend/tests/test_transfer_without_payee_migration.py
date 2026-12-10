"""Dropping the transfer payee relationship preserves child history (#0387)."""

import sqlite3

from test_migrations import _alembic


def test_payee_removal_preserves_transfer_occurrence_and_ledger_links(tmp_path):
    database = tmp_path / "payee-free-transfer.test.db"
    _alembic(database, "upgrade", "0019_recurring_transfers")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO accounts(id,name,kind,opening_balance) VALUES(1,'Source','checking',10000),(2,'Destination','savings',20000)"
        )
        connection.execute(
            "INSERT INTO payees(id,name) VALUES(1,'Legacy transfer text')"
        )
        connection.execute(
            "INSERT INTO recurring_items(id,kind,payee_id,account_id,to_account_id,amount,frequency,next_date) VALUES(1,'bill',1,1,2,1234,'monthly','2026-01-31')"
        )
        connection.execute(
            "INSERT INTO ledger_entries(id,account_id,date,amount,payee,kind,source) VALUES(1,1,'2026-01-31',-1234,'Transfer','transfer','manual'),(2,2,'2026-01-31',1234,'Transfer','transfer','manual')"
        )
        connection.execute(
            "INSERT INTO transfers(id,from_entry_id,to_entry_id) VALUES(1,1,2)"
        )
        connection.execute(
            "INSERT INTO recurring_occurrences(id,item_id,seq,due_date,status,ledger_entry_id,scheduled_amount) VALUES(1,1,0,'2026-01-31','entered',1,1234),(2,1,1,'2026-02-28','pending',NULL,NULL)"
        )
        connection.execute(
            "INSERT INTO recurring_occurrence_overrides(item_id,due_date,amount) VALUES(1,'2026-02-28',1500)"
        )
        connection.execute(
            "INSERT INTO ledger_occurrence_links(id,ledger_entry_id,occurrence_id,source,status) VALUES(1,1,1,'manual','accepted')"
        )
        tables = [
            "accounts",
            "payees",
            "ledger_entries",
            "transfers",
            "recurring_occurrences",
            "recurring_occurrence_overrides",
            "ledger_occurrence_links",
        ]
        before = {
            table: connection.execute(f"SELECT * FROM {table}").fetchall()
            for table in tables
        }
    _alembic(database, "upgrade", "head")
    with sqlite3.connect(database) as connection:
        for table, rows in before.items():
            assert connection.execute(f"SELECT * FROM {table}").fetchall() == rows
        assert connection.execute(
            "SELECT payee_id,to_account_id FROM recurring_items"
        ).fetchone() == (None, 2)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
