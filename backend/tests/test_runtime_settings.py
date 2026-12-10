"""DB-free unit tests for the runtime-editable settings store (story #0198).

Covers the registry's contract with the rest of the app (defaults, bounds, the
retired variable names), the server-side validation that used to live in
pydantic and at boot, and the all-or-nothing shape of a partial write. The
database-backed halves — the migration's columns, the one-shot adoption, and the
API — are exercised in ``tests/test_integration.py``.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import runtime_settings
from app.runtime_settings import (
    DEFAULTS,
    SETTINGS_BY_NAME,
    STORED_SETTINGS,
    SettingsValidationError,
)


def test_every_registered_setting_matches_the_snapshot_it_fills() -> None:
    """The registry and the dataclass state the same defaults; keep them equal.

    They are written twice on purpose — once for the API contract and the
    migration, once for typing — and a drift would ship a column whose default
    is not the default the Settings page shows beside the control.
    """
    for setting in STORED_SETTINGS:
        assert hasattr(DEFAULTS, setting.name), setting.name
        assert getattr(DEFAULTS, setting.name) == setting.default, setting.name
    assert len(SETTINGS_BY_NAME) == len(STORED_SETTINGS)


def test_a_setting_names_the_variable_it_retired() -> None:
    assert SETTINGS_BY_NAME["local_timezone"].env_var == "MIDINERO_LOCAL_TIMEZONE"
    assert (
        SETTINGS_BY_NAME["chat_turn_timeout_seconds"].env_var
        == "MIDINERO_CHAT_TURN_TIMEOUT_SECONDS"
    )


def test_sensitive_settings_are_write_gated() -> None:
    """Only Admin may change financial settings or desktop access."""
    gated = {s.name for s in STORED_SETTINGS if s.write_gated}
    assert gated == {
        "local_timezone",
        "codex_home_owned",
        "desktop_token_required",
        "desktop_port",
    }


def test_desktop_preferences_are_not_adopted_from_environment(monkeypatch):
    monkeypatch.setenv("MIDINERO_DESKTOP_PORT", "8123")
    monkeypatch.setenv("MIDINERO_DESKTOP_TOKEN_REQUIRED", "false")
    retired = runtime_settings.retired_env_values()
    assert "desktop_port" not in retired
    assert "desktop_token_required" not in retired


# ---- validation -------------------------------------------------------------


def _coerce(name: str, value: object) -> Any:
    return runtime_settings.coerce(SETTINGS_BY_NAME[name], value)


def test_a_bad_iana_zone_is_rejected_at_the_request_not_at_boot() -> None:
    with pytest.raises(SettingsValidationError) as excinfo:
        _coerce("local_timezone", "Mars/Olympus_Mons")
    assert excinfo.value.field == "local_timezone"
    assert "IANA" in excinfo.value.message
    assert _coerce("local_timezone", " Europe/Lisbon ") == "Europe/Lisbon"


def test_a_non_positive_duration_is_rejected() -> None:
    for bad in ("0", "-1", "-0.5"):
        with pytest.raises(SettingsValidationError) as excinfo:
            _coerce("chat_turn_timeout_seconds", bad)
        assert "greater than 0" in excinfo.value.message
    assert _coerce("chat_turn_timeout_seconds", "0.001") == pytest.approx(0.001)


def test_retries_accept_zero_but_not_a_negative() -> None:
    assert _coerce("chat_model_retries", "0") == 0
    with pytest.raises(SettingsValidationError):
        _coerce("chat_model_retries", "-1")
    with pytest.raises(SettingsValidationError) as excinfo:
        _coerce("chat_model_retries", "1.5")
    assert "whole number" in excinfo.value.message


def test_the_searches_per_turn_stay_bounded() -> None:
    """The server rejects an unbounded count regardless of what a UI sends."""
    assert _coerce("web_search_max_uses", "10") == 10
    with pytest.raises(SettingsValidationError):
        _coerce("web_search_max_uses", "0")
    with pytest.raises(SettingsValidationError) as excinfo:
        _coerce("web_search_max_uses", "1000")
    assert "at most 10" in excinfo.value.message


def test_a_decimal_setting_is_exact_and_bounded() -> None:
    price = runtime_settings.StoredSetting(
        name="example_price",
        label="Example price",
        group="ai",
        kind="decimal",
        default=Decimal("0"),
        help="",
        minimum=Decimal(0),
    )
    value = runtime_settings.coerce(price, "0.27")
    assert isinstance(value, Decimal)
    # The exactness is the point: 0.27 as a float is 0.2700000000000000177…
    assert value == Decimal("0.27")
    with pytest.raises(SettingsValidationError):
        runtime_settings.coerce(price, "-0.01")
    assert runtime_settings.coerce(price, "0") == Decimal("0")


def test_clearing_a_route_means_the_fall_back_not_an_empty_model_name() -> None:
    assert _coerce("chat_reasoning_effort", "   ") == ""
    # The chat model falls back to the Codex profile's model (#0326).
    assert _coerce("chat_model", "") == ""
    # A setting that has no fall-back cannot be cleared.
    with pytest.raises(SettingsValidationError) as excinfo:
        _coerce("local_timezone", "")
    assert "must not be empty" in excinfo.value.message


def test_no_stored_setting_names_a_provider_url() -> None:
    """The base URL comes from the Codex profile only (#0326)."""
    assert "deepinfra_base_url" not in runtime_settings.SETTINGS_BY_NAME
    assert all(s.kind != "url" for s in runtime_settings.STORED_SETTINGS)


def test_a_boolean_accepts_the_shapes_an_env_var_used_to() -> None:
    assert _coerce("web_search_live", "1") is True
    assert _coerce("web_search_live", "off") is False
    assert _coerce("web_search_live", True) is True
    with pytest.raises(SettingsValidationError):
        _coerce("web_search_live", "maybe")


def test_a_payload_is_validated_whole_before_any_of_it_is_applied() -> None:
    """A rejected write changes nothing, including its own good half."""
    with pytest.raises(SettingsValidationError) as excinfo:
        runtime_settings.coerce_updates(
            {"chat_model": "good/Model", "web_search_max_uses": "999"}
        )
    assert excinfo.value.field == "web_search_max_uses"


def test_an_unknown_name_is_refused_by_name() -> None:
    with pytest.raises(SettingsValidationError) as excinfo:
        runtime_settings.coerce_updates({"deepinfra_api_key": "sk-nope"})
    assert excinfo.value.field == "deepinfra_api_key"
    assert "not a configurable setting" in excinfo.value.message


# ---- the snapshot -----------------------------------------------------------


def test_a_row_missing_a_column_falls_back_to_that_setting_s_default() -> None:
    """An unmigrated fixture row, or a file missing a key, must not fail a request."""
    snapshot = runtime_settings.snapshot(
        SimpleNamespace(local_timezone="Europe/Berlin"), {}
    )
    assert snapshot.local_timezone == "Europe/Berlin"
    assert snapshot.chat_model == DEFAULTS.chat_model
    assert snapshot.chat_turn_timeout_seconds == DEFAULTS.chat_turn_timeout_seconds


def test_each_setting_is_read_from_its_own_home() -> None:
    """Per-file from the row, app-wide from the file, never the other way (#0425)."""
    snapshot = runtime_settings.snapshot(
        SimpleNamespace(local_timezone="Europe/Berlin", chat_model="row/Model"),
        {"local_timezone": "Asia/Tokyo", "chat_model": "file/Model"},
    )
    assert snapshot.local_timezone == "Europe/Berlin"
    assert snapshot.chat_model == "file/Model"
    per_file = {s.name for s in STORED_SETTINGS if s.per_file}
    assert per_file == {"local_timezone"}


def test_numeric_values_arrive_in_the_types_callers_expect() -> None:
    snapshot = runtime_settings.snapshot(
        SimpleNamespace(),
        {"chat_sse_heartbeat_seconds": Decimal("15.000")},
    )
    assert isinstance(snapshot.chat_sse_heartbeat_seconds, float)
    assert snapshot.chat_sse_heartbeat_seconds == 15.0


def test_install_and_reset_move_the_process_wide_snapshot() -> None:
    runtime_settings.install(replace(DEFAULTS, chat_model="fast/Model"))
    assert runtime_settings.current().chat_model == "fast/Model"
    runtime_settings.reset()
    assert runtime_settings.current() == DEFAULTS


# ---- the retired environment variables --------------------------------------


def test_a_retired_variable_is_found_in_the_process_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runtime_settings, "_REPO_ROOT_ENV", Path("/nonexistent/.env"))
    monkeypatch.setenv("MIDINERO_LOCAL_TIMEZONE", "Europe/Lisbon")
    monkeypatch.setenv("MIDINERO_CHAT_MODEL_RETRIES", "  ")
    found = runtime_settings.retired_env_values()
    assert found["local_timezone"] == "Europe/Lisbon"
    # Set-but-blank is not set: it would adopt an empty value over a default.
    assert "chat_model_retries" not in found


def test_a_retired_variable_set_only_in_dotenv_still_counts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """``.env`` is the documented source of truth and is not always exported.

    ``scripts/lib/db.sh`` exports these, but a bare ``uv run uvicorn`` does not,
    and a variable a deployment believes it has set must be adopted and reported
    either way.
    """
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        '# a comment\n\nMIDINERO_CHAT_MODEL="custom/Model"\nNOT_A_SETTING=ignored\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime_settings, "_REPO_ROOT_ENV", dotenv)
    monkeypatch.delenv("MIDINERO_CHAT_MODEL", raising=False)
    assert runtime_settings.retired_env_values()["chat_model"] == "custom/Model"


def test_privacy_mask_is_not_a_setting():
    assert "mask_amounts" not in SETTINGS_BY_NAME
    assert not hasattr(runtime_settings.RuntimeSettings(), "mask_amounts")
