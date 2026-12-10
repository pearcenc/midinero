"""Populated SQLite evidence for the irreversible single-label collapse (#0375)."""

import sqlite3
from datetime import date
from pathlib import Path

import pytest
from test_migrations import _alembic, _migrate

from app import reporting


def _rows(
    connection: sqlite3.Connection, table: str, excluded: set[str]
) -> list[tuple[object, ...]]:
    columns = [
        row[1]
        for row in connection.execute(f"PRAGMA table_info({table})")
        if row[1] not in excluded
    ]
    return connection.execute(
        f"SELECT {', '.join(columns)} FROM {table} ORDER BY id"
    ).fetchall()


def test_populated_single_label_conversion_preserves_financial_history(
    tmp_path: Path,
) -> None:
    database = tmp_path / "single-labels.test.db"
    _alembic(database, "upgrade", "0016_workflow_help")
    assignments = [
        (1, None, []),
        (2, None, [2]),
        (3, None, [2, 1]),
        (4, 3, []),
        (5, 3, [2, 1]),
        (6, None, [2]),
        (7, 2, [2]),
    ]
    preserved = (
        "accounts",
        "payees",
        "import_batches",
        "imports",
        "ledger_entries",
        "recurring_items",
        "recurring_occurrences",
        "recurring_occurrence_overrides",
        "transfers",
    )
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executemany(
            "INSERT INTO accounts (id,name,kind,opening_balance) VALUES (?,?,'checking',100000)",
            [(1, "Synthetic checking"), (2, "Synthetic savings")],
        )
        connection.execute(
            "INSERT INTO payees (id,name) VALUES (1,'Synthetic merchant')"
        )
        connection.execute("INSERT INTO import_batches (id,source) VALUES (1,'bank')")
        connection.execute(
            "INSERT INTO imports (id,batch_id,account_id,inserted_count,skipped_count) VALUES (1,1,1,7,0)"
        )
        connection.executemany(
            "INSERT INTO tags (id,name,color,spending_visible) VALUES (?,?,?,?)",
            [
                (1, "Essentials", "#112233", 0),
                (2, "Household", "#445566", 1),
                (3, "Explicit", "#778899", 0),
                (4, "Unused", "#aabbcc", 1),
            ],
        )
        for identity, category, tags in assignments:
            kind = "transfer" if identity == 6 else "withdrawal"
            connection.execute(
                "INSERT INTO ledger_entries (id,account_id,date,amount,payee,kind,source,fitid,import_id,budget_category_id) VALUES (?,1,'2026-10-01',?,'Synthetic',?,'imported',?,1,?)",
                (identity, -1234 * identity, kind, f"synthetic-{identity}", category),
            )
            connection.execute(
                "INSERT INTO recurring_items (id,kind,payee_id,account_id,amount,frequency,next_date,anchor_day,remaining_count,budget_category_id) VALUES (?,'bill',1,1,1234,'monthly','2026-10-31',31,3,?)",
                (identity, category),
            )
            connection.execute(
                "INSERT INTO recurring_occurrences (id,item_id,seq,due_date,status,scheduled_amount) VALUES (?,?,0,'2026-09-30','skipped',1250)",
                (identity, identity),
            )
            connection.execute(
                "INSERT INTO recurring_occurrence_overrides (id,item_id,due_date,amount) VALUES (?,?,'2026-10-31',1500)",
                (identity, identity),
            )
            for tag in tags:
                connection.execute(
                    "INSERT INTO ledger_entry_tags (ledger_entry_id,tag_id) VALUES (?,?)",
                    (identity, tag),
                )
                connection.execute(
                    "INSERT INTO recurring_item_tags (item_id,tag_id) VALUES (?,?)",
                    (identity, tag),
                )
        connection.execute(
            "INSERT INTO ledger_entries (id,account_id,date,amount,payee,kind,source) VALUES (8,2,'2026-10-01',7404,'Synthetic transfer','transfer','manual')"
        )
        connection.execute(
            "INSERT INTO transfers (id,from_entry_id,to_entry_id) VALUES (1,6,8)"
        )
        connection.execute(
            "INSERT INTO amazon_ledger_tags (id,ledger_entry_id,order_ids,item_names,tag_id) VALUES (1,5,'synthetic-order','Synthetic item',1)"
        )
        connection.execute(
            "INSERT INTO purchase_classification_runs (id,uid,status,input_payload,prompt_version) VALUES (1,'00000000000000000000000000000001','succeeded','{}','synthetic')"
        )
        connection.execute(
            "INSERT INTO purchase_classification_entries (id,run_id,entry_key,ledger_entry_id,evidence,proposal_tag_id,abstained,confidence,rationale,decision,final_tag_id,decided_at) VALUES (1,1,5,5,'{}',1,0,9000,'Synthetic','replaced',3,'2026-10-01 12:00:00')"
        )
        before = {
            table: _rows(connection, table, {"budget_category_id"})
            for table in preserved
        }
        catalog = _rows(connection, "tags", set())
        provenance = _rows(connection, "amazon_ledger_tags", {"tag_id"})
        classifier = _rows(
            connection,
            "purchase_classification_entries",
            {"proposal_tag_id", "final_tag_id"},
        )
        totals = connection.execute(
            "SELECT account_id,sum(amount) FROM ledger_entries GROUP BY account_id ORDER BY account_id"
        ).fetchall()
        assert connection.execute(
            "SELECT count(*) FROM ledger_entry_tags"
        ).fetchone() == (7,)
        assert connection.execute(
            "SELECT count(*) FROM ledger_entries WHERE budget_category_id IS NOT NULL"
        ).fetchone() == (3,)

    # Not head: 0031 drops the Amazon and classifier tables checked below.
    _alembic(database, "upgrade", "0030_one_proposal_per_occurrence")
    with sqlite3.connect(database) as connection:
        reporting.register_functions(connection, today=lambda: date(2026, 10, 16))
        after = {
            table: _rows(
                connection,
                table,
                # Columns later migrations add (#0380, #0387, #0417).
                {
                    "label_id",
                    "budget_only",
                    "to_account_id",
                    "sha256",
                    "first_date",
                    "last_date",
                },
            )
            for table in preserved
        }
        assert connection.execute(
            "SELECT count(*) FROM recurring_items WHERE budget_only != 0"
        ).fetchone() == (0,)
        assert before == after
        expected = [(1, None), (2, 2), (3, 1), (4, 3), (5, 3), (6, 2), (7, 2)]
        assert (
            connection.execute(
                "SELECT id,label_id FROM ledger_entries WHERE id<8 ORDER BY id"
            ).fetchall()
            == expected
        )
        assert (
            connection.execute(
                "SELECT id,label_id FROM recurring_items ORDER BY id"
            ).fetchall()
            == expected
        )
        assert connection.execute(
            "SELECT count(*) FROM ledger_entries WHERE label_id IS NOT NULL"
        ).fetchone() == (6,)
        assert (
            connection.execute(
                "SELECT account_id,sum(amount) FROM ledger_entries GROUP BY account_id ORDER BY account_id"
            ).fetchall()
            == totals
            == [(1, -34552), (2, 7404)]
        )
        assert _rows(connection, "labels", set()) == catalog
        assert _rows(connection, "amazon_ledger_labels", {"label_id"}) == provenance
        assert connection.execute(
            "SELECT label_id FROM amazon_ledger_labels"
        ).fetchone() == (1,)
        assert (
            _rows(
                connection,
                "purchase_classification_entries",
                {"proposal_label_id", "final_label_id"},
            )
            == classifier
        )
        assert connection.execute(
            "SELECT proposal_label_id,final_label_id FROM purchase_classification_entries"
        ).fetchone() == (1, 3)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert tables.isdisjoint(
            {"tags", "ledger_entry_tags", "recurring_item_tags", "amazon_ledger_tags"}
        )
        for table in ("ledger_entries", "recurring_items"):
            assert "budget_category_id" not in {
                row[1] for row in connection.execute(f"PRAGMA table_info({table})")
            }
        connection.set_authorizer(reporting.authorize)
        for view in reporting.CURATED_VIEWS:
            connection.execute(f"SELECT * FROM {view.name}").fetchall()
        for table in tables:
            if table.startswith("sqlite_"):
                continue
            with pytest.raises(sqlite3.DatabaseError):
                connection.execute(f"SELECT * FROM {table}").fetchall()


def test_a_failed_collapse_leaves_the_old_file_and_revision_intact(
    tmp_path: Path,
) -> None:
    database = tmp_path / "refused-labels.test.db"
    _alembic(database, "upgrade", "0016_workflow_help")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO accounts (id,name,kind,opening_balance) VALUES (1,'Synthetic','checking',0)"
        )
        connection.execute(
            "INSERT INTO ledger_entries (id,account_id,date,amount,payee,kind,source) VALUES (1,1,'2026-10-01',-1234,'Synthetic','manual','manual')"
        )
        connection.execute(
            "CREATE TRIGGER synthetic_refusal BEFORE UPDATE ON ledger_entries BEGIN SELECT RAISE(ABORT,'synthetic classification refusal'); END"
        )
        schema = connection.execute(
            "SELECT name,sql FROM sqlite_master ORDER BY name"
        ).fetchall()
    result = _migrate(database)
    assert result.returncode != 0
    with sqlite3.connect(database) as connection:
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone() == ("0016_workflow_help",)
        assert (
            connection.execute(
                "SELECT name,sql FROM sqlite_master ORDER BY name"
            ).fetchall()
            == schema
        )
        assert connection.execute(
            "SELECT amount,budget_category_id FROM ledger_entries"
        ).fetchone() == (-1234, None)
