"""The baseline is the schema, and stays the schema (story #0303).

The inherited module here tested nine PostgreSQL backfills against ephemeral
databases created on a server. None of those revisions exists any more — the
chain was squashed to one baseline — so this is a different set of questions:

* does a fresh file reach the current schema through the one revision, and
* does that schema still *equal* the ORM metadata, so a model change without a
  revision is a failing gate rather than a drift nobody notices.

The second is what replaces the 46-revision history as the thing that keeps the
schema honest. It is also the check that makes Alembic's SQLite batch mode safe
to rely on later: batch mode recreates a table from its *reflected* definition
and silently drops what the reflection did not carry, and this compares the
result against the metadata rather than against the intent.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from conftest import system_subprocess_environment
from sqlalchemy import Connection, create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError

from app.db import apply_connect_pragmas
from app.models import Base, is_app_fts_table
from app.schema_version import head_revision

_BACKEND_DIR = Path(__file__).resolve().parents[1]


def _migrate(database: Path, **environment: str) -> subprocess.CompletedProcess[str]:
    """Run the container entrypoint's own command against *database*."""
    return subprocess.run(
        [sys.executable, "-m", "app.migrate"],
        cwd=_BACKEND_DIR,
        env={
            **system_subprocess_environment(),
            # Fresh databases intentionally adopt the machine timezone. Pin the
            # test harness so its expected baseline does not depend on the
            # runner host; individual adoption tests override this value.
            "TZ": "America/New_York",
            "MIDINERO_DATABASE_URL": f"sqlite+aiosqlite:///{database}",
            # This test's own settings file, never the checkout's (#0425).
            "MIDINERO_SETTINGS_FILE": os.environ["MIDINERO_SETTINGS_FILE"],
            **environment,
        },
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def migrated(tmp_path: Path) -> Path:
    database = tmp_path / "midinero.test.db"
    result = _migrate(database)
    assert result.returncode == 0, result.stderr
    return database


def test_a_fresh_file_reaches_head_through_the_chain(migrated: Path) -> None:
    engine = create_engine(f"sqlite:///{migrated}")
    with engine.connect() as connection:
        stored = connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()
        assert (
            connection.execute(text("SELECT count(*) FROM mcp_access")).scalar_one()
            == 0
        )
    assert stored == head_revision()
    # The chain extends the baseline rather than replacing it, which is the
    # property #0303 asked for and #0304 is the first use of.
    assert head_revision() == "0037_playbooks"


#: Check constraints SQLAlchemy emits for a non-native ``Enum``. They are in the
#: database and they are correct, but the metadata carries them inside the
#: column *type* rather than as table-level constraints, so a reflection-based
#: comparison reports each as something to drop. Named explicitly rather than
#: matched by shape, so a genuinely unexpected constraint still fails.
ENUM_CHECK_CONSTRAINTS: frozenset[str] = frozenset()


#: Named table-level checks. ``compare_metadata`` does not compare check
#: constraints at all, so these are asserted the same way as the enum ones.
NAMED_CHECK_CONSTRAINTS = frozenset(
    {
        "ck_occurrence_amount_recorded_when_resolved",
        "ck_occurrence_override_positive",
        "ck_report_revision",
        "ck_report_revision_positive",
        "ck_report_content_bytes",
        "ck_report_title",
        "ck_report_render_status",
        "ck_budget_only_bill",
        "ck_mcp_access_singleton",
    }
)


def _outside_the_fts_index(name: str | None, type_: str, _parents: object) -> bool:
    """The FTS5 table is migration-only DDL, not ``Base.metadata`` (#0327)."""
    return not (type_ == "table" and is_app_fts_table(name))


def test_the_migrated_schema_equals_the_orm_metadata(migrated: Path) -> None:
    """A model change without a revision fails here, not in production.

    ``compare_metadata`` is what ``alembic revision --autogenerate`` runs; an
    empty diff means there is nothing left to generate.
    """
    engine = create_engine(f"sqlite:///{migrated}")
    with engine.connect() as connection:
        context = MigrationContext.configure(
            connection,
            opts={
                "compare_type": True,
                "render_as_batch": True,
                "include_name": _outside_the_fts_index,
            },
        )
        diff = compare_metadata(context, Base.metadata)
        # SQLAlchemy omits ON DELETE while reflecting SQLite inline FKs (#0365).
        # Check those options against SQLite itself before normalizing the diff.
        for table in ("ledger_entries", "recurring_items"):
            fk = [
                row
                for row in connection.exec_driver_sql(
                    f"PRAGMA foreign_key_list({table})"
                )
                if row[3] == "label_id"
            ]
            assert len(fk) == 1
            assert (fk[0][2], fk[0][4], fk[0][6]) == ("labels", "id", "SET NULL")
        diff = [
            entry
            for entry in diff
            if not (
                entry[0] in {"add_fk", "remove_fk"}
                and entry[1].table.name in {"ledger_entries", "recurring_items"}
                and list(entry[1].column_keys) == ["label_id"]
                and [element.target_fullname for element in entry[1].elements]
                == ["labels.id"]
                and entry[1].ondelete in {None, "SET NULL"}
            )
        ]
    unexplained = [
        entry
        for entry in diff
        if not (
            entry[0] == "remove_constraint"
            and getattr(entry[1], "name", None) in ENUM_CHECK_CONSTRAINTS
        )
    ]
    assert unexplained == [], unexplained


def test_the_constraints_a_reflection_cannot_compare_are_really_there(
    migrated: Path,
) -> None:
    """The blind spot of the comparison above, asserted directly.

    The enum check constraints are reported as removable because the metadata
    carries them inside a column type, so their *absence* would not fail the
    comparison either. They are read out of ``sqlite_master`` here instead.
    """
    engine = create_engine(f"sqlite:///{migrated}")
    with engine.connect() as connection:
        schema = "\n".join(
            row[0]
            for row in connection.execute(
                text("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")
            )
        )
    for constraint in ENUM_CHECK_CONSTRAINTS | NAMED_CHECK_CONSTRAINTS:
        assert constraint in schema, constraint


def test_every_table_the_app_declares_exists(migrated: Path) -> None:
    engine = create_engine(f"sqlite:///{migrated}")
    present = set(inspect(engine).get_table_names())
    assert set(Base.metadata.tables) <= present


def test_the_application_settings_singleton_is_materialized(migrated: Path) -> None:
    """The per-file row the app reads on every boot, with its defaults (#0425)."""
    engine = create_engine(f"sqlite:///{migrated}")
    settings_table = Base.metadata.tables["application_settings"]
    with engine.connect() as connection:
        rows = connection.execute(settings_table.select()).mappings().all()
        columns = {
            row[1]
            for row in connection.execute(
                text("PRAGMA table_info(application_settings)")
            )
        }
    engine.dispose()
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == 1
    assert row["query_financial_data_enabled"] is True
    assert row["local_timezone"] == "America/New_York"
    assert columns == {
        "id",
        "query_financial_data_enabled",
        "local_timezone",
        "updated_at",
    }


def test_migrating_a_database_already_at_head_applies_nothing(
    migrated: Path,
) -> None:
    """The entrypoint runs on every start; the second run must be a no-op.

    This is what the PostgreSQL advisory lock protected on a server with several
    containers. One process owns one file, so the property is simply that a
    second upgrade finds the schema at head and changes nothing.
    """
    engine = create_engine(f"sqlite:///{migrated}")
    with engine.connect() as connection:
        before = connection.execute(
            text("SELECT sql FROM sqlite_master ORDER BY name")
        ).fetchall()

    result = _migrate(migrated)
    assert result.returncode == 0, result.stderr
    assert f"schema at head: {head_revision()}" in result.stdout

    with engine.connect() as connection:
        after = connection.execute(
            text("SELECT sql FROM sqlite_master ORDER BY name")
        ).fetchall()
    assert before == after


def test_a_first_run_creates_the_directory_it_was_pointed_at(tmp_path: Path) -> None:
    """A bundle's first launch has no application directory at all (#0311).

    SQLite does not create one; it fails to open. Owner-only, because a personal
    finance database is not a shared file.
    """
    directory = tmp_path / "Application Support" / "midinero"
    result = _migrate(directory / "midinero.db")
    assert result.returncode == 0, result.stderr
    assert (directory / "midinero.db").is_file()
    if os.name != "nt":
        assert directory.stat().st_mode & 0o777 == 0o700


def test_a_new_database_adopts_the_machine_timezone(tmp_path: Path) -> None:
    """And an existing one keeps whatever the user chose (#0311).

    `local_timezone` is the app's single date basis, so the migration default
    left in place on somebody else's machine is bug #0190's condition arriving
    by a new route.
    """
    database = tmp_path / "midinero.test.db"
    assert _migrate(database, TZ="Asia/Tokyo").returncode == 0

    settings_table = Base.metadata.tables["application_settings"]
    engine = create_engine(f"sqlite:///{database}")
    with engine.connect() as connection:
        assert (
            connection.execute(settings_table.select())
            .mappings()
            .one()["local_timezone"]
            == "Asia/Tokyo"
        )

    # A second run against the same file changes nothing, whatever the machine
    # now says: a deliberate choice must survive the next start.
    assert _migrate(database, TZ="Europe/London").returncode == 0
    with engine.connect() as connection:
        assert (
            connection.execute(settings_table.select())
            .mappings()
            .one()["local_timezone"]
            == "Asia/Tokyo"
        )


def test_the_baseline_has_no_postgresql_left_in_it() -> None:
    """The two extensions, the PL/pgSQL and the grants are gone, not ported."""
    source = (_BACKEND_DIR / "alembic" / "versions" / "0001_baseline.py").read_text()
    body = source.split('"""', 2)[2]  # skip the docstring, which names them
    for banned in (
        "CREATE EXTENSION",
        "gin_trgm_ops",
        "plpgsql",
        "DO $$",
        "GRANT",
        "postgresql_where",
    ):
        assert banned not in body, banned


def _alembic(database: Path, *arguments: str) -> None:
    """Run one alembic command against *database*, the way a checkout would."""
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *arguments],
        cwd=_BACKEND_DIR,
        env={
            **system_subprocess_environment(),
            "MIDINERO_DATABASE_URL": f"sqlite+aiosqlite:///{database}",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("revision", ["0034_mcp_access", "0037_playbooks"])
def test_chat_rollback_preserves_installed_database_data(
    tmp_path: Path, revision: str
) -> None:
    database = tmp_path / "chat-rollback.test.db"
    _alembic(database, "upgrade", revision)
    engine = create_engine(f"sqlite:///{database}")
    tables = ["accounts", "chat_sessions", "chat_uploads"]
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO accounts (id, name, kind, opening_balance)"
                " VALUES (1, 'Synthetic', 'checking', 1234)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO chat_sessions (id, uid, title)"
                " VALUES (1, '00000000000000000000000000000001', 'Synthetic chat')"
            )
        )
        upload = Base.metadata.tables["chat_uploads"]
        connection.execute(
            upload.insert().values(
                session_id=1,
                name="synthetic.qfx",
                media_type="application/x-qfx",
                size_bytes=12,
                sha256="a" * 64,
            )
        )
        if revision == "0037_playbooks":
            connection.execute(
                upload.update().values(capture_receipt="synthetic-receipt")
            )
            connection.execute(
                text(
                    "INSERT INTO playbooks (id, revision, archived)"
                    " VALUES ('00000000000000000000000000000002', 1, 0)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO chat_tool_policies"
                    " (id, binding, service_id, revision, tool, chat_scope, mode)"
                    " VALUES ('00000000000000000000000000000003', 'synthetic',"
                    " 'builtin', '1', 'set_label', 0, 'always')"
                )
            )
            tables.extend(["playbooks", "chat_tool_policies"])
        columns = {
            table: [col["name"] for col in inspect(connection).get_columns(table)]
            for table in tables
        }
        snapshots = {
            table: connection.execute(
                text(f"SELECT {', '.join(columns[table])} FROM {table}")
            ).all()
            for table in tables
        }

    result = _migrate(database)
    assert result.returncode == 0, result.stderr
    with engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            == "0037_playbooks"
        )
        for table, rows in snapshots.items():
            assert (
                connection.execute(
                    text(f"SELECT {', '.join(columns[table])} FROM {table}")
                ).all()
                == rows
            )
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
        assert connection.execute(text("PRAGMA integrity_check")).scalar_one() == "ok"
    engine.dispose()


def test_0003_carries_a_differing_pending_amount_into_an_override(
    tmp_path: Path,
) -> None:
    """A pending amount that differs from its series survives as an override;
    one that copies the series is dropped, and a resolved one is kept (#0318).

    The file is real data from here on, so the rebuild of
    ``recurring_occurrences`` has to keep the link that points at it.
    """
    database = tmp_path / "midinero.test.db"
    _alembic(database, "upgrade", "0002_agent_reporting_views")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(text("PRAGMA foreign_keys = ON"))
        connection.execute(
            text(
                "INSERT INTO accounts (id, name, kind, opening_balance) "
                "VALUES (1, 'Checking', 'checking', 0)"
            )
        )
        connection.execute(text("INSERT INTO payees (id, name) VALUES (1, 'Power')"))
        for item_id in (1, 2):
            connection.execute(
                text(
                    "INSERT INTO recurring_items (id, kind, payee_id, account_id, "
                    "amount, frequency, next_date, active) VALUES "
                    "(:id, 'bill', 1, 1, 12000, 'monthly', '2026-11-01', 1)"
                ),
                {"id": item_id},
            )
        connection.execute(
            text(
                "INSERT INTO ledger_entries (id, account_id, date, amount, payee, "
                "kind, source) VALUES "
                "(1, 1, '2026-10-01', -11500, 'Power', 'manual', 'manual')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO recurring_occurrences (id, item_id, seq, due_date, "
                "scheduled_amount, status, ledger_entry_id) VALUES "
                "(1, 1, 0, '2026-10-01', 11500, 'entered', 1), "
                "(2, 1, 1, '2026-11-01', 18000, 'pending', NULL), "
                "(3, 2, 0, '2026-11-01', 12000, 'pending', NULL)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO ledger_occurrence_links (ledger_entry_id, "
                "occurrence_id, source, status) VALUES (1, 1, 'manual', 'accepted')"
            )
        )

    result = _migrate(database)
    assert result.returncode == 0, result.stderr

    with engine.connect() as connection:
        overrides = connection.execute(
            text("SELECT item_id, due_date, amount FROM recurring_occurrence_overrides")
        ).all()
        occurrences = connection.execute(
            text("SELECT id, scheduled_amount FROM recurring_occurrences ORDER BY id")
        ).all()
        links = connection.execute(
            text("SELECT occurrence_id FROM ledger_occurrence_links")
        ).all()
        violations = connection.execute(text("PRAGMA foreign_key_check")).all()
    app_engine = create_engine(f"sqlite:///{database}")
    event.listen(app_engine, "connect", lambda raw, _record: apply_connect_pragmas(raw))
    with app_engine.connect() as connection:
        effective = connection.execute(
            text(
                "SELECT recurring_item_id, scheduled_amount_cents "
                "FROM agent_reporting_recurring_items ORDER BY recurring_item_id"
            )
        ).all()
    assert [tuple(row) for row in overrides] == [(1, "2026-11-01", 18000)]
    assert [tuple(row) for row in occurrences] == [(1, 11500), (2, None), (3, None)]
    assert [tuple(row) for row in links] == [(1,)]
    assert violations == []
    # The curated views were recreated and read the carried-over amount.
    assert [tuple(row) for row in effective] == [(1, 18000), (2, 12000)]

    # A pending occurrence cannot be given a copied amount again.
    with (
        pytest.raises(IntegrityError, match="ck_occurrence_amount_recorded"),
        engine.begin() as connection,
    ):
        connection.execute(
            text("UPDATE recurring_occurrences SET scheduled_amount = 1 WHERE id = 3")
        )


def test_0003_downgrade_puts_the_amounts_back(tmp_path: Path) -> None:
    """Downgrading writes each pending occurrence's effective amount back."""
    database = tmp_path / "midinero.test.db"
    _alembic(database, "upgrade", "0016_workflow_help")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO accounts (id, name, kind, opening_balance) "
                "VALUES (1, 'Checking', 'checking', 0)"
            )
        )
        connection.execute(text("INSERT INTO payees (id, name) VALUES (1, 'Power')"))
        connection.execute(
            text(
                "INSERT INTO recurring_items (id, kind, payee_id, account_id, "
                "amount, frequency, next_date, active) VALUES "
                "(1, 'bill', 1, 1, 12000, 'monthly', '2026-11-01', 1), "
                "(2, 'bill', 1, 1, 5000, 'monthly', '2026-11-01', 1)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO recurring_occurrences (id, item_id, seq, due_date, "
                "status) VALUES (1, 1, 0, '2026-11-01', 'pending'), "
                "(2, 2, 0, '2026-11-01', 'pending')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO recurring_occurrence_overrides (item_id, due_date, "
                "amount) VALUES (1, '2026-11-01', 18000)"
            )
        )

    _alembic(database, "downgrade", "0002_agent_reporting_views")

    with engine.connect() as connection:
        amounts = connection.execute(
            text("SELECT id, scheduled_amount FROM recurring_occurrences ORDER BY id")
        ).all()
        tables = {
            row[0]
            for row in connection.execute(
                text("SELECT name FROM sqlite_master WHERE type = 'table'")
            )
        }
    assert [tuple(row) for row in amounts] == [(1, 18000), (2, 5000)]
    assert "recurring_occurrence_overrides" not in tables


def test_0004_adds_the_override_relation_to_a_file_at_0003(tmp_path: Path) -> None:
    """A file migrated by a build that stopped at 0003 gains the new relation
    and column; the views come from the code, so 0004 only recreates them."""
    database = tmp_path / "midinero.test.db"
    _alembic(database, "upgrade", "0003_occurrence_amount_overrides")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(text("DROP VIEW agent_reporting_recurring_amount_overrides"))
    assert _migrate(database).returncode == 0
    with engine.connect() as connection:
        views = {
            row[0]
            for row in connection.execute(
                text("SELECT name FROM sqlite_master WHERE type = 'view'")
            )
        }
        recurring_items = connection.execute(
            text(
                "SELECT sql FROM sqlite_master "
                "WHERE name = 'agent_reporting_recurring_items'"
            )
        ).scalar_one()
    assert "agent_reporting_recurring_amount_overrides" in views
    assert "next_amount_overridden" in recurring_items


def _settings_columns(connection: Connection) -> set[str]:
    return {
        row[1]
        for row in connection.execute(text("PRAGMA table_info(application_settings)"))
    }


def _view_names(connection: Connection) -> set[str]:
    return {
        row[0]
        for row in connection.execute(
            text("SELECT name FROM sqlite_master WHERE type = 'view'")
        )
    }


def test_0005_replaces_the_deepinfra_routes_with_codex_overrides(
    tmp_path: Path,
) -> None:
    """The DeepInfra columns go; the routes become empty overrides (#0326)."""
    database = tmp_path / "midinero.test.db"
    _alembic(database, "upgrade", "0004_override_reporting")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        views_before = _view_names(connection)
        connection.execute(
            text(
                "UPDATE application_settings SET deepinfra_model = 'deepinfra/Old', "
                "local_timezone = 'Europe/Lisbon'"
            )
        )
    _alembic(database, "upgrade", "0005_codex_model_routes")
    with engine.connect() as connection:
        columns = _settings_columns(connection)
        row = connection.execute(
            text(
                "SELECT chat_model, research_model, local_timezone "
                "FROM application_settings"
            )
        ).one()
        views_after = _view_names(connection)
    assert {"chat_model", "research_model"} <= columns
    assert not {c for c in columns if c.startswith("deepinfra_")}
    # A DeepInfra model name means nothing to a Codex provider; it is not kept.
    assert tuple(row) == ("", "", "Europe/Lisbon")
    assert views_after == views_before


def test_0005_downgrade_restores_the_deepinfra_columns(tmp_path: Path) -> None:
    database = tmp_path / "midinero.test.db"
    _alembic(database, "upgrade", "0005_codex_model_routes")
    _alembic(database, "downgrade", "0004_override_reporting")
    engine = create_engine(f"sqlite:///{database}")
    with engine.connect() as connection:
        columns = _settings_columns(connection)
        views = _view_names(connection)
    assert {"deepinfra_base_url", "deepinfra_model", "deepinfra_research_model"} <= (
        columns
    )
    assert not {"chat_model", "research_model"} & columns
    assert "agent_reporting_recurring_items" in views


_EFFORT_COLUMNS = {
    "chat_reasoning_effort",
    "research_reasoning_effort",
    "purchase_classifier_reasoning_effort",
}


def test_0006_adds_an_empty_effort_per_route(tmp_path: Path) -> None:
    """Each route gets its own effort, empty: the profile's (#0330)."""
    database = tmp_path / "midinero.test.db"
    _alembic(database, "upgrade", "0005_codex_model_routes")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(text("UPDATE application_settings SET chat_model = 'm'"))
    _alembic(database, "upgrade", "0006_reasoning_effort_per_route")
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT chat_model, chat_reasoning_effort, research_reasoning_effort, "
                "purchase_classifier_reasoning_effort FROM application_settings"
            )
        ).one()
    assert tuple(row) == ("m", "", "", "")


def test_0006_downgrade_drops_the_effort_columns(tmp_path: Path) -> None:
    database = tmp_path / "midinero.test.db"
    _alembic(database, "upgrade", "0006_reasoning_effort_per_route")
    _alembic(database, "downgrade", "0005_codex_model_routes")
    engine = create_engine(f"sqlite:///{database}")
    with engine.connect() as connection:
        columns = _settings_columns(connection)
        views = _view_names(connection)
    assert not _EFFORT_COLUMNS & columns
    assert "agent_reporting_recurring_items" in views


def test_0007_replaces_the_tavily_bound_with_the_hosted_search_settings(
    tmp_path: Path,
) -> None:
    """The result cap goes; a per-turn bound and a live/cached mode come (#0329)."""
    database = tmp_path / "midinero.test.db"
    _alembic(database, "upgrade", "0006_reasoning_effort_per_route")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        views_before = _view_names(connection)
        connection.execute(
            text("UPDATE application_settings SET tavily_max_results = 9")
        )
    _alembic(database, "upgrade", "0007_hosted_web_search")
    with engine.connect() as connection:
        columns = _settings_columns(connection)
        row = connection.execute(
            text(
                "SELECT web_search_max_uses, web_search_live FROM application_settings"
            )
        ).one()
        views_after = _view_names(connection)
    assert "tavily_max_results" not in columns
    assert tuple(row) == (3, 0)
    assert views_after == views_before


def test_0007_downgrade_restores_the_tavily_bound(tmp_path: Path) -> None:
    database = tmp_path / "midinero.test.db"
    _alembic(database, "upgrade", "0007_hosted_web_search")
    _alembic(database, "downgrade", "0006_reasoning_effort_per_route")
    engine = create_engine(f"sqlite:///{database}")
    with engine.connect() as connection:
        columns = _settings_columns(connection)
        views = _view_names(connection)
    assert "tavily_max_results" in columns
    assert not {"web_search_max_uses", "web_search_live"} & columns
    assert "agent_reporting_recurring_items" in views


def test_retiring_tagging_state_preserves_chat_history(tmp_path: Path) -> None:
    database = tmp_path / "retired-tagging.test.db"
    old = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "0008_chat_web_citations"],
        cwd=_BACKEND_DIR,
        env={
            **system_subprocess_environment(),
            "MIDINERO_DATABASE_URL": f"sqlite+aiosqlite:///{database}",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert old.returncode == 0, old.stderr
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO chat_sessions (id, uid, title, tagging_workflow) VALUES (1, '00000000000000000000000000000001', 'Review', '{\"state\":\"review\"}')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO chat_messages (id, session_id, role, content) VALUES (1, 1, 'assistant', 'Reviewed proposal')"
            )
        )
    migrated = _migrate(database)
    assert migrated.returncode == 0, migrated.stderr
    with engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT title FROM chat_sessions WHERE id=1")
            ).scalar_one()
            == "Review"
        )
        assert (
            connection.execute(
                text("SELECT content FROM chat_messages WHERE id=1")
            ).scalar_one()
            == "Reviewed proposal"
        )
        assert "tagging_workflow" not in {
            row[1]
            for row in connection.execute(text("PRAGMA table_info(chat_sessions)"))
        }
    engine.dispose()


@pytest.mark.parametrize("ambiguous", [False, True])
def test_0012_repairs_only_an_evidenced_chain(tmp_path: Path, ambiguous: bool) -> None:
    database = tmp_path / "anchor.test.db"
    _alembic(database, "upgrade", "0011_custom_model_sources")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO accounts (id, name, kind, opening_balance) VALUES (1, 'Checking', 'checking', 0)"
            )
        )
        conn.execute(text("INSERT INTO payees (id, name) VALUES (1, 'Power')"))
        conn.execute(
            text(
                "INSERT INTO recurring_items (id, kind, payee_id, account_id, amount, frequency, next_date, remaining_count) VALUES (1, 'bill', 1, 1, 10000, 'monthly', '2026-03-28', 2)"
            )
        )
        for seq, due, status, amount in [
            (0, "2026-01-31", "skipped", 10000),
            (1, "2026-02-28", "skipped", 10000),
            (2, "2026-03-28", "pending", None),
        ]:
            if ambiguous and seq == 1:
                due = "2026-02-27"
            conn.execute(
                text(
                    "INSERT INTO recurring_occurrences (item_id, seq, due_date, status, scheduled_amount) VALUES (1, :seq, :due, :status, :amount)"
                ),
                {"seq": seq, "due": due, "status": status, "amount": amount},
            )
        conn.execute(
            text(
                "INSERT INTO recurring_occurrence_overrides (item_id, due_date, amount) VALUES (1, '2026-04-28', 12345)"
            )
        )
    result = _migrate(database)
    assert result.returncode == 0, result.stderr
    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT anchor_day, next_date, remaining_count FROM recurring_items")
        ).one() == ((28, "2026-03-28", 2) if ambiguous else (31, "2026-03-31", 2))
        assert conn.execute(
            text("SELECT due_date, amount FROM recurring_occurrence_overrides")
        ).one() == (("2026-04-28" if ambiguous else "2026-04-30"), 12345)
        rows = conn.execute(
            text(
                "SELECT due_date, scheduled_amount FROM recurring_occurrences ORDER BY seq"
            )
        ).all()
        assert rows[:2] == [
            ("2026-01-31", 10000),
            ("2026-02-27" if ambiguous else "2026-02-28", 10000),
        ]
        assert rows[-1] == ("2026-03-28" if ambiguous else "2026-03-31", None)
        assert conn.execute(text("PRAGMA foreign_key_check")).all() == []


def test_0013_preserves_tags_and_defaults_existing_amounts_to_unclassified(
    tmp_path: Path,
) -> None:
    database = tmp_path / "classification.test.db"
    _alembic(database, "upgrade", "0012_recurring_anchor")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO accounts (id, name, kind, opening_balance) VALUES (1, 'Synthetic checking', 'checking', 0)"
            )
        )
        conn.execute(
            text("INSERT INTO payees (id, name) VALUES (1, 'Synthetic utility')")
        )
        conn.execute(
            text(
                "INSERT INTO tags (id, name, color) VALUES (1, 'Ordinary A', '#112233'), (2, 'Ordinary B', '#445566'), (3, 'Budget only', '#778899')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO ledger_entries (id, account_id, date, amount, payee, kind, source) VALUES (1, 1, '2026-10-01', -1234, 'Synthetic', 'withdrawal', 'manual')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO ledger_entry_tags (ledger_entry_id, tag_id) VALUES (1, 1), (1, 2)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO recurring_items (id, kind, payee_id, account_id, amount, frequency, next_date) VALUES (1, 'bill', 1, 1, 1234, 'monthly', '2026-10-01')"
            )
        )
    _alembic(database, "upgrade", "0013_budget_category")
    with engine.begin() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        for table in ("ledger_entries", "recurring_items"):
            assert (
                conn.execute(
                    text(f"SELECT budget_category_id FROM {table}")
                ).scalar_one()
                is None
            )
            conn.execute(text(f"UPDATE {table} SET budget_category_id=3"))
        conn.execute(text("DELETE FROM tags WHERE id=3"))
        for table in ("ledger_entries", "recurring_items"):
            assert (
                conn.execute(
                    text(f"SELECT budget_category_id FROM {table}")
                ).scalar_one()
                is None
            )
        assert conn.execute(
            text("SELECT tag_id FROM ledger_entry_tags ORDER BY tag_id")
        ).scalars().all() == [1, 2]
        assert (
            conn.execute(text("SELECT amount FROM ledger_entries")).scalar_one()
            == -1234
        )
        assert conn.execute(text("PRAGMA foreign_key_check")).all() == []


def test_0014_preserves_existing_chat_and_financial_rows(tmp_path: Path) -> None:
    database = tmp_path / "reports.test.db"
    _alembic(database, "upgrade", "0013_budget_category")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO accounts (id, name, kind, opening_balance) VALUES (1, 'Synthetic', 'checking', 1234)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO chat_sessions (id, uid, title) VALUES (1, '00000000000000000000000000000001', 'Synthetic conversation')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO chat_messages (id, session_id, role, content) VALUES (1, 1, 'user', 'Synthetic request')"
            )
        )
        before = {
            table: connection.execute(text(f"SELECT * FROM {table}")).all()
            for table in ("accounts", "chat_sessions", "chat_messages")
        }
    _alembic(database, "upgrade", "head")
    with engine.connect() as connection:
        for table, rows in before.items():
            expected = [(*row, 0) for row in rows] if table == "chat_sessions" else rows
            assert connection.execute(text(f"SELECT * FROM {table}")).all() == expected
        assert (
            connection.execute(text("SELECT count(*) FROM chat_reports")).scalar() == 0
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM chat_report_revisions")
            ).scalar()
            == 0
        )
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []


def test_0015_adds_mask_default_without_changing_existing_settings(
    tmp_path: Path,
) -> None:
    database = tmp_path / "privacy.test.db"
    _alembic(database, "upgrade", "0014_chat_reports")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE application_settings SET chat_model = 'synthetic-model', local_timezone = 'Europe/Lisbon'"
            )
        )
    _alembic(database, "upgrade", "0026_import_fingerprint")
    with engine.begin() as connection:
        row = connection.execute(
            text(
                "SELECT mask_amounts, chat_model, local_timezone FROM application_settings"
            )
        ).one()
        assert row == (0, "synthetic-model", "Europe/Lisbon")
        connection.execute(text("UPDATE application_settings SET mask_amounts = 1"))
    engine.dispose()
    _alembic(database, "upgrade", "0026_import_fingerprint")
    engine = create_engine(f"sqlite:///{database}")
    with engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT mask_amounts FROM application_settings")
            ).scalar_one()
            == 1
        )


def test_0021_preserves_existing_settings_and_defaults_to_private_access(tmp_path):
    database = tmp_path / "desktop-access.test.db"
    _alembic(database, "upgrade", "0020_transfer_without_payee")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(text("UPDATE application_settings SET mask_amounts = 1"))
    _alembic(database, "upgrade", "0026_import_fingerprint")
    with engine.connect() as connection:
        assert connection.execute(
            text(
                "SELECT desktop_token_required, desktop_port, mask_amounts FROM application_settings"
            )
        ).one() == (1, 0, 1)
    engine.dispose()


def test_0016_adds_empty_help_preferences_and_preserves_masking(tmp_path: Path) -> None:
    database = tmp_path / "help.test.db"
    _alembic(database, "upgrade", "0015_privacy_mask")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE application_settings SET mask_amounts = 1, chat_model = 'synthetic-model'"
            )
        )
    _alembic(database, "upgrade", "0026_import_fingerprint")
    with engine.connect() as connection:
        assert connection.execute(
            text(
                "SELECT help_dismissals, mask_amounts, chat_model FROM application_settings"
            )
        ).one() == ("{}", 1, "synthetic-model")


def test_0027_drops_the_stored_mask_and_keeps_other_settings(tmp_path: Path) -> None:
    database = tmp_path / "mask-in-memory.test.db"
    _alembic(database, "upgrade", "0026_import_fingerprint")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE application_settings SET mask_amounts = 1, "
                "local_timezone = 'Europe/Lisbon'"
            )
        )
    engine.dispose()
    _alembic(database, "upgrade", "0027_mask_in_memory")
    engine = create_engine(f"sqlite:///{database}")
    with engine.connect() as connection:
        columns = {
            row[1]
            for row in connection.execute(
                text("PRAGMA table_info(application_settings)")
            )
        }
        assert "mask_amounts" not in columns
        assert (
            connection.execute(
                text("SELECT local_timezone FROM application_settings")
            ).scalar_one()
            == "Europe/Lisbon"
        )
    engine.dispose()


def test_0029_adds_an_empty_grid_layouts_table_and_keeps_settings(
    tmp_path: Path,
) -> None:
    """Saved layouts start empty, so every grid opens at its defaults (#0437)."""
    database = tmp_path / "grid-layouts.test.db"
    _alembic(database, "upgrade", "0028_app_wide_settings_file")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE application_settings SET local_timezone = 'Europe/Lisbon'")
        )
    engine.dispose()
    _alembic(database, "upgrade", "0029_grid_layouts")
    engine = create_engine(f"sqlite:///{database}")
    with engine.connect() as connection:
        columns = {
            row[1]
            for row in connection.execute(text("PRAGMA table_info(grid_layouts)"))
        }
        assert columns == {"grid_id", "layout", "updated_at"}
        assert (
            connection.execute(text("SELECT count(*) FROM grid_layouts")).scalar() == 0
        )
        assert (
            connection.execute(
                text("SELECT local_timezone FROM application_settings")
            ).scalar_one()
            == "Europe/Lisbon"
        )
    engine.dispose()
    _alembic(database, "downgrade", "0028_app_wide_settings_file")
    engine = create_engine(f"sqlite:///{database}")
    with engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT name FROM sqlite_master WHERE name = 'grid_layouts'")
            ).first()
            is None
        )
    engine.dispose()


def test_0030_keeps_one_proposal_per_occurrence(tmp_path: Path) -> None:
    """Duplicate proposals collapse to one, a hand-picked one first (#0440)."""
    database = tmp_path / "one-proposal.test.db"
    _alembic(database, "upgrade", "0029_grid_layouts")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO accounts (id, name, kind, opening_balance) "
                "VALUES (1, 'Checking', 'checking', 0)"
            )
        )
        connection.execute(text("INSERT INTO payees (id, name) VALUES (1, 'Power')"))
        connection.execute(
            text(
                "INSERT INTO recurring_items (id, kind, payee_id, account_id, "
                "amount, frequency, next_date, active) VALUES "
                "(1, 'bill', 1, 1, 12000, 'monthly', '2026-11-01', 1), "
                "(2, 'bill', 1, 1, 12000, 'monthly', '2026-11-01', 1)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO recurring_occurrences (id, item_id, seq, due_date, "
                "status) VALUES (1, 1, 0, '2026-11-01', 'pending'), "
                "(2, 2, 0, '2026-11-01', 'pending')"
            )
        )
        for entry_id in range(1, 6):
            connection.execute(
                text(
                    "INSERT INTO ledger_entries (id, account_id, date, amount, "
                    "payee, kind, source) VALUES "
                    "(:id, 1, '2026-11-01', -12000, 'Power', 'manual', 'imported')"
                ),
                {"id": entry_id},
            )
        connection.execute(
            text(
                "INSERT INTO ledger_occurrence_links (id, ledger_entry_id, "
                "occurrence_id, source, status) VALUES "
                "(1, 1, 1, 'auto', 'proposed'), (2, 2, 1, 'manual', 'proposed'), "
                "(3, 3, 1, 'auto', 'proposed'), (4, 4, 2, 'auto', 'proposed'), "
                "(5, 5, 2, 'auto', 'proposed')"
            )
        )
    engine.dispose()
    _alembic(database, "upgrade", "0030_one_proposal_per_occurrence")
    engine = create_engine(f"sqlite:///{database}")
    with engine.connect() as connection:
        statuses = connection.execute(
            text("SELECT id, status FROM ledger_occurrence_links ORDER BY id")
        ).all()
    assert [tuple(row) for row in statuses] == [
        (1, "superseded"),
        (2, "proposed"),
        (3, "superseded"),
        (4, "proposed"),
        (5, "superseded"),
    ]
    with (
        pytest.raises(IntegrityError, match="UNIQUE"),
        engine.begin() as connection,
    ):
        connection.execute(
            text("UPDATE ledger_occurrence_links SET status = 'proposed' WHERE id = 1")
        )
    engine.dispose()
    _alembic(database, "downgrade", "0029_grid_layouts")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE ledger_occurrence_links SET status = 'proposed' WHERE id = 1")
        )
    engine.dispose()


def test_0031_drops_the_amazon_import_and_keeps_the_labels(tmp_path: Path) -> None:
    """The import's tables and grid layouts go; an applied label stays."""
    database = tmp_path / "remove-amazon.test.db"
    _alembic(database, "upgrade", "0030_one_proposal_per_occurrence")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        for statement in (
            "INSERT INTO accounts (id, name, kind, opening_balance) "
            "VALUES (1, 'Card', 'credit_card', 0)",
            "INSERT INTO labels (id, name) VALUES (1, 'Household')",
            "INSERT INTO ledger_entries (id, account_id, date, amount, payee, "
            "kind, source, label_id) VALUES "
            "(1, 1, '2026-11-01', -2680, 'AMAZON MKTPL', 'manual', 'imported', 1)",
            "INSERT INTO amazon_import_sessions (id, uid) "
            "VALUES (1, '00000000000000000000000000000001')",
            "INSERT INTO amazon_staged_orders (id, session_id, order_id, kind) "
            "VALUES (1, 1, 'synthetic-order', 'retail')",
            "INSERT INTO amazon_ledger_labels (id, ledger_entry_id, order_ids, "
            "label_id) VALUES (1, 1, 'synthetic-order', 1)",
            "INSERT INTO purchase_classification_runs (id, uid, "
            "import_session_id, status, input_payload, prompt_version) VALUES "
            "(1, '00000000000000000000000000000002', 1, 'succeeded', '{}', 'v')",
            "INSERT INTO grid_layouts (grid_id, layout) VALUES "
            "('amazon-review', '{}'), ('ledger', '{}')",
        ):
            connection.execute(text(statement))
    engine.dispose()
    _alembic(database, "upgrade", "0031_remove_amazon_import")
    engine = create_engine(f"sqlite:///{database}")
    with engine.connect() as connection:
        tables = {
            row[0]
            for row in connection.execute(
                text("SELECT name FROM sqlite_master WHERE type = 'table'")
            )
        }
        assert not {
            name
            for name in tables
            if name.startswith(("amazon_", "purchase_classification_"))
        }
        assert (
            connection.execute(
                text("SELECT label_id FROM ledger_entries WHERE id = 1")
            ).scalar_one()
            == 1
        )
        assert connection.execute(
            text("SELECT grid_id FROM grid_layouts")
        ).scalars().all() == ["ledger"]
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
    engine.dispose()


def _alembic(database: Path, *args: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=_BACKEND_DIR,
        env={
            **system_subprocess_environment(),
            "MIDINERO_DATABASE_URL": f"sqlite+aiosqlite:///{database}",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("before", "after"),
    [("off", "pyodide"), ("nonsense", "pyodide"), ("pyvisor", "pyvisor")],
)
def test_a_stored_off_sandbox_becomes_pyodide(
    tmp_path: Path, before: str, after: str
) -> None:
    """0024: the sandbox cannot be off, so a stored `off` moves to `pyodide`."""
    database = tmp_path / "always-on.test.db"
    _alembic(database, "upgrade", "0023_pyodide_default_sandbox")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE application_settings SET sandbox_backend = :b"), {"b": before}
        )
    _alembic(database, "upgrade", "0027_mask_in_memory")
    with engine.begin() as connection:
        stored = connection.execute(
            text("SELECT sandbox_backend FROM application_settings")
        ).scalar_one()
    assert stored == after


@pytest.mark.parametrize(
    ("before", "after"), [("off", "pyodide"), ("pyvisor", "pyvisor")]
)
def test_local_pyodide_becomes_the_default_sandbox(
    tmp_path: Path, before: str, after: str
) -> None:
    """0023: an install left `off` moves to `pyodide`; Pyvisor is kept."""
    database = tmp_path / "upgrade.test.db"
    _alembic(database, "upgrade", "0022_sandbox_backend")
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM application_settings"))
        connection.execute(
            text(
                "INSERT INTO application_settings (id, sandbox_backend) VALUES (1, :b)"
            ),
            {"b": before},
        )
    _alembic(database, "upgrade", "0027_mask_in_memory")
    with engine.begin() as connection:
        stored = connection.execute(
            text("SELECT sandbox_backend FROM application_settings")
        ).scalar_one()
        assert stored == after
        connection.execute(text("DELETE FROM application_settings"))
        connection.execute(text("INSERT INTO application_settings (id) VALUES (1)"))
        assert (
            connection.execute(
                text("SELECT sandbox_backend FROM application_settings")
            ).scalar_one()
            == "pyodide"
        )
    engine.dispose()


@pytest.mark.parametrize("legacy", [False, True])
def test_0032_records_earlier_money_imports(tmp_path: Path, legacy: bool) -> None:
    database = tmp_path / "one-money.test.db"
    _alembic(database, "upgrade", "0031_remove_amazon_import")
    engine = create_engine(f"sqlite:///{database}")
    event.listen(engine, "connect", lambda conn, _: apply_connect_pragmas(conn))
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO accounts (id, name, kind, opening_balance) VALUES (1, 'Synthetic', 'checking', 0)"
            )
        )
        rows = [(3, "qfx:older", "2026-10-01 12:00:00")]
        if legacy:
            rows += [
                (1, "mny:late", "2026-11-03 12:00:00"),
                (2, "mny:early", "2026-11-01 12:00:00"),
            ]
        for row_id, fitid, created in rows:
            connection.execute(
                text(
                    "INSERT INTO ledger_entries (id, account_id, date, amount, payee, source, fitid, created_at) VALUES (:id, 1, '2026-10-01', -100, 'Synthetic', 'imported', :fitid, :created)"
                ),
                {"id": row_id, "fitid": fitid, "created": created},
            )
    engine.dispose()
    _alembic(database, "upgrade", "head")
    engine = create_engine(f"sqlite:///{database}")
    event.listen(engine, "connect", lambda conn, _: apply_connect_pragmas(conn))
    with engine.connect() as connection:
        records = connection.execute(
            text("SELECT id, filename, imported_at, summary FROM money_import_record")
        ).all()
        assert records == ([(1, None, "2026-11-01 12:00:00", None)] if legacy else [])
    engine.dispose()
