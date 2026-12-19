"""DB-free unit tests for the read-only configuration diagnostics (story #0202).

The load-bearing assertions here are the negative ones: no secret value reaches
a report under any role, and a credential-bearing URL is masked before it is
returned. Everything else on the System tab is a convenience; those two are the
reason the tab can be served to a ReadOnly viewer at all.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app import config_diagnostics as diag
from app import llm, reporting, runtime_settings
from app.config import Settings

_SECRET = "s3cr3t-never-served"


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "database_url": f"postgresql+asyncpg://app:{_SECRET}@db.example:5432/midinero",
        "identity_roles": "",
        "pyvisor_base_url": "",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _no_ambient_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    """Report source from what the test sets, not from the developer's machine.

    The repo-root ``.env`` holds live values and ``scripts/lib/db.sh`` exports
    them, so "is this variable set?" would otherwise be answered by whoever ran
    the suite. Both channels are closed here and each test opens the one it is
    actually about.
    """
    monkeypatch.setattr(runtime_settings, "_REPO_ROOT_ENV", Path("/nonexistent/.env"))
    for setting in runtime_settings.STORED_SETTINGS:
        monkeypatch.delenv(setting.env_var, raising=False)


# ---- masking ---------------------------------------------------------------


def test_a_connection_url_keeps_its_host_and_loses_its_password() -> None:
    masked = diag.mask_url_credentials(
        "postgresql://midinero_ro:hunter2@db.example.com:5432/midinero"
    )
    assert masked == "postgresql://midinero_ro:***@db.example.com:5432/midinero"
    # The three things a reader needs are all still legible.
    assert "db.example.com" in str(masked)
    assert "5432" in str(masked)
    assert "/midinero" in str(masked)
    assert "hunter2" not in str(masked)


def test_a_url_with_no_credential_is_returned_intact() -> None:
    assert (
        diag.mask_url_credentials("postgresql+asyncpg://localhost:5432/midinero")
        == "postgresql+asyncpg://localhost:5432/midinero"
    )


def test_an_unparseable_url_is_masked_whole_rather_than_echoed() -> None:
    """If it cannot be parsed, it cannot be shown to hold no credential."""
    assert diag.mask_url_credentials("::::not a url::::") == diag.MASKED
    assert diag.mask_url_credentials(None) is None
    assert diag.mask_url_credentials("") is None


# ---- what is never served --------------------------------------------------


def test_no_report_carries_a_secret_value() -> None:
    reports = diag.environment_reports(_settings())
    rendered = " ".join(f"{r.value} {r.note}" for r in reports)
    assert _SECRET not in rendered

    by_name = {r.name: r for r in reports}
    # No API key is configured in the environment any more (#0329).
    assert "tavily_api_key" not in by_name
    # The application URL is present, and masked. It is the only connection
    # there is: the agent's second DSN went with #0304.
    assert "agent_database_url" not in by_name
    assert by_name["database_url"].value == (
        "postgresql+asyncpg://app:***@db.example:5432/midinero"
    )


def test_a_codex_profile_reports_its_mode_provider_and_model_never_its_key(
    codex_configured: Path,
) -> None:
    """The credential is reported by mode only (#0326)."""
    reports = diag.environment_reports(_settings())
    rendered = " ".join(f"{r.value} {r.note} {r.env_var}" for r in reports)
    assert "sk-test-not-real" not in rendered

    by_name = {r.name: r for r in reports}
    credential = by_name["codex_credential"]
    assert credential.value == "API key"
    assert credential.source == diag.SOURCE_CODEX_PROFILE
    assert credential.editable is False
    assert "https://api.openai.com/v1" in str(by_name["codex_provider"].value)
    assert "OpenAI" in str(by_name["codex_provider"].value)
    # The built-in provider sends the program's default model (#0330).
    assert by_name["codex_model"].value == llm.BUILT_IN_ROUTES["chat"].model
    assert by_name["codex_model"].source == diag.SOURCE_DEFAULT
    assert "deepinfra_api_key" not in by_name


def test_each_route_reports_the_effort_it_sends(
    codex_configured: Path, stored_settings: Any
) -> None:
    """Stored efforts are marked stored; the rest are the built-in default (#0330)."""
    by_name = {r.name: r for r in diag.environment_reports(_settings())}
    chat = by_name["chat_reasoning_effort_in_effect"]
    default = llm.BUILT_IN_ROUTES["chat"]
    assert chat.value == f"{default.reasoning_effort} ({default.model})"
    assert chat.source == diag.SOURCE_DEFAULT
    stored_settings(chat_model="fast-m", chat_reasoning_effort="low")
    by_name = {r.name: r for r in diag.environment_reports(_settings())}
    chat = by_name["chat_reasoning_effort_in_effect"]
    assert chat.value == "low (fast-m)"
    assert chat.source == diag.SOURCE_STORED


def test_web_search_reports_the_hosted_mode_and_bound(
    codex_configured: Path, stored_settings: Any
) -> None:
    stored_settings(web_search_max_uses=2, web_search_live=True)
    by_name = {r.name: r for r in diag.environment_reports(_settings())}
    assert (
        by_name["web_search"].value == "hosted by the provider (live), up to 2 per turn"
    )


def test_web_search_on_a_chat_completions_provider_says_why_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "config.toml").write_text(
        'model = "local"\nmodel_provider = "oss"\n', encoding="utf-8"
    )
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    by_name = {r.name: r for r in diag.environment_reports(_settings())}
    assert str(by_name["web_search"].value).startswith("unavailable — ")
    assert "Chat Completions" in str(by_name["web_search"].value)


def test_no_codex_profile_reports_not_configured_with_the_reason() -> None:
    # conftest points CODEX_HOME at an empty directory (#0326).
    by_name = {r.name: r for r in diag.environment_reports(_settings())}
    credential = by_name["codex_credential"]
    assert credential.value == diag.NOT_CONFIGURED
    assert "no Codex profile" in str(credential.note)
    assert "codex login" in str(credential.note)
    assert by_name["codex_provider"].value is None


def test_the_role_map_is_counted_never_named() -> None:
    settings = _settings(
        identity_roles="boss@example.com=Admin, reader@example.test=ReadOnly"
    )
    by_name = {r.name: r for r in diag.environment_reports(settings)}
    entry = by_name["identity_roles"]
    assert entry.value == "2 login→role entries"
    assert "boss@example.com" not in f"{entry.value} {entry.note}"
    assert "reader@example.test" not in f"{entry.value} {entry.note}"


def test_one_mapped_login_is_reported_in_the_singular() -> None:
    settings = _settings(identity_roles="boss@example.com=Admin")
    by_name = {r.name: r for r in diag.environment_reports(settings)}
    assert by_name["identity_roles"].value == "1 login→role entry"


# ---- sources ---------------------------------------------------------------


def test_a_setting_reports_the_environment_when_the_variable_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MIDINERO_PYVISOR_BASE_URL", "https://pyvisor.example.com")
    monkeypatch.delenv("MIDINERO_PYVISOR_MAX_COMMAND_LEN", raising=False)
    settings = _settings(pyvisor_base_url="https://pyvisor.example.com")
    by_name = {r.name: r for r in diag.environment_reports(settings)}
    assert by_name["pyvisor_base_url"].source == diag.SOURCE_ENVIRONMENT
    assert by_name["pyvisor_max_command_len"].source == diag.SOURCE_DEFAULT


def test_every_setting_in_config_reaches_the_system_tab() -> None:
    """Story #0202: *every* non-secret setting is listed, not a chosen subset.

    A setting that exists but is not reported is exactly the configuration that
    gets guessed at, so this is pinned rather than left to whoever adds the next
    field: a new entry in ``app/config.py`` fails here until it is either
    reported or deliberately named below.
    """
    reported = {
        r.name: r
        for r in diag.environment_reports(
            _settings(mcp_token_file="/private/mcp-token")
        )
    }
    missing = sorted(set(Settings.model_fields) - reported.keys())
    assert missing == [], missing
    assert reported["mcp_token_file"].value == diag.CONFIGURED
    assert "/private/mcp-token" not in repr(reported["mcp_token_file"])


def test_every_environment_report_is_marked_not_editable_and_explains_itself() -> None:
    """A setting with no control must say why, not leave the reader wondering."""
    reports = diag.environment_reports(_settings())
    assert all(not r.editable for r in reports)
    must_explain = {
        "database_url",
        "identity_roles",
        "identity_anonymous_role",
        "codex_credential",
        "pyvisor_max_timeout_seconds",
        "test_mode",
    }
    by_name = {r.name: r for r in reports}
    for name in must_explain:
        assert by_name[name].note, name


def test_a_stored_setting_flags_a_retired_variable_that_is_still_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MIDINERO_CHAT_MODEL", "stale/Model")
    reports = {r.name: r for r in diag.stored_reports(runtime_settings.DEFAULTS)}
    stale = reports["chat_model"]
    assert stale.ignored_env_value == "stale/Model"
    # The default is empty, which renders as its fall-back (#0326).
    assert str(stale.value).startswith("(empty")
    assert "ignored" in (stale.note or "")
    # A setting whose variable is unset carries no such warning.
    assert reports["local_timezone"].ignored_env_value is None


def test_an_empty_route_is_rendered_as_its_fall_back_not_as_a_blank() -> None:
    reports = {r.name: r for r in diag.stored_reports(runtime_settings.DEFAULTS)}
    assert reports["chat_model"].value == "(empty — use the default model)"
    assert reports["web_search_live"].value == "off"


def test_a_numeric_setting_reads_as_a_number_not_as_its_column_scale() -> None:
    """A duration is held as `1800.0`; a reader wants `1800`."""
    reports = {r.name: r for r in diag.stored_reports(runtime_settings.DEFAULTS)}
    assert reports["chat_turn_timeout_seconds"].value == "1800 seconds"
    assert reports["web_search_max_uses"].value == "3 searches"


# ---- derived answers -------------------------------------------------------


def test_the_derived_answers_cover_the_expensive_guesses() -> None:
    settings = _settings(
        identity_anonymous_role="Admin",
        identity_roles="boss@example.com=Admin",
    )
    facts = {
        f.name: f
        for f in diag.derived_facts(
            settings,
            financial_query_available=False,
            financial_query_unavailable_reason="no reporting connection",
        )
    }
    # Identity is reported once, as settings rows, not repeated here.
    assert "anonymous_role" not in facts and "mapped_logins" not in facts
    # There is no second connection to resolve any more (#0304): the row says
    # how wide the curated surface is, and that nothing points anywhere else.
    assert facts["reporting_connection"].value == (
        f"{len(reporting.CURATED_RELATIONS)} curated relations"
    )
    assert "nothing to point elsewhere" in (facts["reporting_connection"].detail or "")
    assert facts["financial_query"].value == "unavailable"
    assert facts["financial_query"].detail == "no reporting connection"
    # The sandbox is never off (#0419); this host's install decides the rest.
    assert facts["compute_sandbox"].value.startswith("Local Python (Pyodide)")
    assert set(facts) == {"reporting_connection", "financial_query", "compute_sandbox"}


def test_a_missing_local_host_is_a_configuration_error(tmp_path: Path) -> None:
    """With no Pyodide host the sandbox is still on, and the fact says why (#0419)."""
    settings = _settings(sandbox_dir=str(tmp_path / "none"), sandbox_channel_fd=-1)
    facts = {
        f.name: f
        for f in diag.derived_facts(
            settings,
            financial_query_available=True,
            financial_query_unavailable_reason=None,
            sandbox_backend="pyvisor",
        )
    }
    fact = facts["compute_sandbox"]
    assert fact.value == "Local Python (Pyodide): not installed"
    detail = fact.detail or ""
    assert detail.startswith("Pyvisor server is selected but unavailable:")
    assert "Configuration error" in detail and "make sandbox-fetch" in detail


def test_a_registered_sandbox_and_available_sql_are_reported_as_such() -> None:
    settings = _settings(pyvisor_base_url="https://pyvisor.example.com")
    facts = {
        f.name: f
        for f in diag.derived_facts(
            settings,
            financial_query_available=True,
            financial_query_unavailable_reason=None,
            sandbox_backend="pyvisor",
        )
    }
    assert facts["compute_sandbox"].value == "Pyvisor server"
    assert "sent to that server" in (facts["compute_sandbox"].detail or "")
    assert facts["financial_query"].value == "available"
    assert facts["financial_query"].detail is None
