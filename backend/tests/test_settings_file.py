"""The app-wide settings file and the one-time copy into it (story #0425)."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import system_subprocess_environment

from app import runtime_settings, settings_file
from app.runtime_settings import SettingsValidationError
from app.settings_file import SettingsFileError

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_OLD_REVISION = "0027_mask_in_memory"


# ---- the file ---------------------------------------------------------------


def test_a_fresh_install_gets_a_complete_owner_only_file(_own_settings_file: Path):
    assert settings_file.ensure() is True
    document = json.loads(_own_settings_file.read_text())
    assert set(document) == set(settings_file.KEYS)
    assert document["desktop_token_required"] is True
    assert document["sandbox_backend"] == "pyodide"
    assert "local_timezone" not in document
    assert "query_financial_data_enabled" not in document
    if os.name != "nt":
        assert stat.S_IMODE(_own_settings_file.stat().st_mode) == 0o600
    assert settings_file.ensure() is False


def test_a_deleted_file_is_recreated_complete(_own_settings_file: Path):
    settings_file.update({"chat_model": "chosen/Model"})
    _own_settings_file.unlink()
    assert settings_file.values() == settings_file.defaults()
    assert set(json.loads(_own_settings_file.read_text())) == set(settings_file.KEYS)


def test_values_keep_their_types_through_the_file(_own_settings_file: Path):
    settings_file.update(
        {
            "chat_turn_timeout_seconds": "42.5",
            "help_dismissals": {"bills": True},
        }
    )
    settings_file.clear_cache()
    loaded = settings_file.values()
    assert loaded["chat_turn_timeout_seconds"] == 42.5
    assert loaded["help_dismissals"] == {"bills": True}


def test_an_update_is_all_or_nothing(_own_settings_file: Path):
    settings_file.update({"chat_model": "kept/Model"})
    before = _own_settings_file.read_bytes()
    with pytest.raises(SettingsValidationError) as excinfo:
        settings_file.update({"chat_model": "new/Model", "web_search_max_uses": 99})
    assert excinfo.value.field == "web_search_max_uses"
    assert _own_settings_file.read_bytes() == before


def test_a_per_file_setting_cannot_be_written_to_the_file():
    with pytest.raises(SettingsValidationError):
        settings_file.update({"local_timezone": "Asia/Tokyo"})


def test_another_process_s_write_is_seen(_own_settings_file: Path):
    assert settings_file.values()["chat_model"] == ""
    document = json.loads(_own_settings_file.read_text())
    document["chat_model"] = "written/Elsewhere"
    _own_settings_file.write_text(json.dumps(document) + "\n" * 3)
    assert settings_file.values()["chat_model"] == "written/Elsewhere"


def test_a_file_that_is_not_json_names_the_file(_own_settings_file: Path):
    _own_settings_file.write_text("{not json")
    with pytest.raises(SettingsFileError) as excinfo:
        settings_file.values()
    assert str(_own_settings_file) in str(excinfo.value)
    assert "not valid JSON" in str(excinfo.value)
    assert _own_settings_file.read_text() == "{not json"


def test_an_invalid_value_names_the_file_and_the_field(_own_settings_file: Path):
    _own_settings_file.write_text(json.dumps({"desktop_port": 70000}))
    with pytest.raises(SettingsFileError) as excinfo:
        settings_file.values()
    assert excinfo.value.field == "desktop_port"
    assert f"{_own_settings_file}: desktop_port" in str(excinfo.value)


def test_unknown_keys_are_ignored_with_a_warning(
    _own_settings_file: Path, caplog: pytest.LogCaptureFixture
):
    _own_settings_file.write_text(json.dumps({"mask_amounts": True}))
    assert settings_file.values() == settings_file.defaults()
    assert "mask_amounts" in caplog.text


def test_retired_chat_settings_are_preserved_without_exposing_them(
    _own_settings_file: Path,
):
    retired = {
        "chat_mcp_services": [{"id": "synthetic", "enabled": True}],
        "chat_policy_installation": "00000000-0000-0000-0000-000000000001",
    }
    _own_settings_file.write_text(json.dumps(retired))
    assert settings_file.values() == settings_file.defaults()

    saved = settings_file.update({"chat_model": "chosen/Model"})
    assert saved["chat_model"] == "chosen/Model"
    assert retired.keys().isdisjoint(saved)
    document = json.loads(_own_settings_file.read_text())
    assert {name: document[name] for name in retired} == retired


def test_custom_endpoints_are_validated(_own_settings_file: Path):
    endpoint = "a" * 32
    _own_settings_file.write_text(
        json.dumps(
            {
                "custom_model_sources": {
                    endpoint: {
                        "name": "Synthetic",
                        "base_url": "http://example.invalid",
                        "wire_api": "chat",
                        "models": {},
                        "efforts": {},
                    }
                }
            }
        )
    )
    with pytest.raises(SettingsFileError) as excinfo:
        settings_file.values()
    assert excinfo.value.field == "custom_model_sources"


def test_a_stored_classifier_route_is_dropped_not_refused(_own_settings_file: Path):
    endpoint = "a" * 32
    _own_settings_file.write_text(
        json.dumps(
            {
                "custom_model_sources": {
                    endpoint: {
                        "name": "Synthetic",
                        "base_url": "https://example.invalid/v1",
                        "wire_api": "chat",
                        "models": {"chat": "m", "classifier": "old"},
                        "efforts": {"classifier": "low"},
                    }
                }
            }
        )
    )
    stored = json.loads(settings_file.values()["custom_model_sources"])
    assert stored[endpoint]["models"] == {"chat": "m"}
    assert stored[endpoint]["efforts"] == {}


# ---- startup ----------------------------------------------------------------


def _run(
    code: list[str], database: Path, settings: Path, **environment: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *code],
        cwd=_BACKEND_DIR,
        env={
            **system_subprocess_environment(),
            "MIDINERO_DATABASE_URL": f"sqlite+aiosqlite:///{database}",
            "MIDINERO_SETTINGS_FILE": str(settings),
            **environment,
        },
        capture_output=True,
        text=True,
        check=False,
    )


def _migrate(database: Path, settings: Path, **environment: str):
    return _run(["-m", "app.migrate"], database, settings, **environment)


def _alembic_to(database: Path, revision: str) -> None:
    result = _run(
        ["-m", "alembic", "upgrade", revision], database, Path("/nonexistent.test.json")
    )
    assert result.returncode == 0, result.stderr


_LIFESPAN = (
    "import asyncio\n"
    "from app.main import app, lifespan\n"
    "async def boot():\n"
    "    async with lifespan(app):\n"
    "        pass\n"
    "asyncio.run(boot())\n"
)


def test_a_server_on_an_unmigrated_database_does_not_create_the_file(
    tmp_path: Path,
):
    """Otherwise MIGRATE_ON_START=0 would write defaults before the copy (#0425)."""
    database = tmp_path / "old.test.db"
    settings = tmp_path / "settings.test.json"
    _alembic_to(database, _OLD_REVISION)
    booted = _run(["-c", _LIFESPAN], database, settings)
    assert booted.returncode != 0
    assert not settings.exists()


def test_a_broken_file_stops_startup_naming_file_and_field(tmp_path: Path):
    database = tmp_path / "app.test.db"
    settings = tmp_path / "settings.test.json"
    assert _migrate(database, settings).returncode == 0
    settings.write_text(json.dumps({"web_search_max_uses": "lots"}))
    booted = _run(["-c", _LIFESPAN], database, settings)
    assert booted.returncode != 0
    assert f"{settings}: web_search_max_uses" in booted.stderr
    assert json.loads(settings.read_text()) == {"web_search_max_uses": "lots"}


# ---- the one-time copy ------------------------------------------------------


def _customize(database: Path) -> None:
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE application_settings SET chat_model = 'copied/Model', "
            "desktop_port = 8123, desktop_token_required = 0, "
            "chat_turn_timeout_seconds = 42500, "
            "purchase_classifier_input_per_million_usd = 270000, "
            "help_dismissals = '{\"bills\": true}', sandbox_backend = 'off', "
            "local_timezone = 'Asia/Tokyo'"
        )
        connection.commit()
    finally:
        connection.close()


def _columns(database: Path) -> set[str]:
    connection = sqlite3.connect(database)
    try:
        return {
            row[1]
            for row in connection.execute("PRAGMA table_info(application_settings)")
        }
    finally:
        connection.close()


def test_an_existing_install_keeps_its_values(tmp_path: Path):
    database = tmp_path / "old.test.db"
    settings = tmp_path / "settings.test.json"
    _alembic_to(database, _OLD_REVISION)
    _customize(database)

    result = _migrate(database, settings)
    assert result.returncode == 0, result.stderr
    document = json.loads(settings.read_text())
    assert document["chat_model"] == "copied/Model"
    assert document["desktop_port"] == 8123
    assert document["desktop_token_required"] is False
    assert document["chat_turn_timeout_seconds"] == 42.5
    assert document["help_dismissals"] == {"bills": True}
    # A value the chain would have rewritten is not copied as it was.
    assert document["sandbox_backend"] == "pyodide"
    assert _columns(database) == {
        "id",
        "query_financial_data_enabled",
        "local_timezone",
        "updated_at",
    }
    connection = sqlite3.connect(database)
    try:
        zone = connection.execute(
            "SELECT local_timezone FROM application_settings"
        ).fetchone()[0]
    finally:
        connection.close()
    assert zone == "Asia/Tokyo"


def test_a_failed_copy_leaves_the_database_unchanged(tmp_path: Path):
    database = tmp_path / "old.test.db"
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("")
    settings = blocker / "settings.test.json"
    _alembic_to(database, _OLD_REVISION)
    _customize(database)
    before = database.read_bytes()

    result = _migrate(database, settings)
    assert result.returncode != 0
    assert "settings file not created" in result.stderr
    assert database.read_bytes() == before
    assert "chat_model" in _columns(database)


def test_a_second_old_database_does_not_overwrite_the_file(tmp_path: Path):
    first, second = tmp_path / "first.test.db", tmp_path / "second.test.db"
    settings = tmp_path / "settings.test.json"
    for database in (first, second):
        _alembic_to(database, _OLD_REVISION)
    _customize(first)
    assert _migrate(first, settings).returncode == 0
    connection = sqlite3.connect(second)
    try:
        connection.execute("UPDATE application_settings SET chat_model = 'second'")
        connection.commit()
    finally:
        connection.close()
    assert _migrate(second, settings).returncode == 0
    assert json.loads(settings.read_text())["chat_model"] == "copied/Model"
    assert "chat_model" not in _columns(second)


def test_a_database_migrated_with_the_copy_off_contributes_nothing(tmp_path: Path):
    database = tmp_path / "opened.test.db"
    settings = tmp_path / "settings.test.json"
    _alembic_to(database, _OLD_REVISION)
    _customize(database)
    result = _migrate(database, settings, MIDINERO_SETTINGS_COPY="0")
    assert result.returncode == 0, result.stderr
    assert json.loads(settings.read_text()) == json.loads(
        settings_file._encode(settings_file.defaults())
    )
    assert "desktop_token_required" not in _columns(database)


def test_a_new_database_gets_a_default_file(tmp_path: Path):
    settings = tmp_path / "settings.test.json"
    result = _migrate(tmp_path / "new.test.db", settings)
    assert result.returncode == 0, result.stderr
    assert set(json.loads(settings.read_text())) == set(settings_file.KEYS)


def test_every_app_wide_registry_setting_is_in_the_file():
    for setting in runtime_settings.STORED_SETTINGS:
        assert (setting.name in settings_file.KEYS) is not setting.per_file
