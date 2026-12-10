"""The contract a deployment has to satisfy (story #0215).

Configuration was already environment-shaped, and #0197 already decided which
settings live in the environment and which live in the settings row. What was
missing is the part a *container* depends on: which variables it must be given,
what a missing `.env` means, and whether the paths that have only ever been
driven from a developer's home directory work when that directory is not there.

Three of those had never been exercised outside a working copy, and each is
pinned here.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app import config_diagnostics as diag
from app.config import Settings

_ENV_EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"


# ---- the .env file: absent is normal ----------------------------------------


def test_a_missing_env_file_is_normal(tmp_path: Path) -> None:
    """`config.py` resolves `.env` relative to the module, which inside the
    image is a path that need not exist. Pydantic tolerates that; this says so
    out loud, because "the file is missing" must never read as a misconfiguration.
    """
    settings = Settings(_env_file=tmp_path / "definitely-not-here.env")
    assert settings.database_url.startswith("sqlite+aiosqlite://")


def test_process_environment_beats_a_mounted_env_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The precedence an operator needs to know before mounting one."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "MIDINERO_DATABASE_URL=sqlite+aiosqlite:///fromfile.db\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("MIDINERO_DATABASE_URL", raising=False)
    assert "fromfile" in Settings(_env_file=env_file).database_url
    monkeypatch.setenv("MIDINERO_DATABASE_URL", "sqlite+aiosqlite:///fromenv.db")
    assert "fromenv" in Settings(_env_file=env_file).database_url


# ---- the list itself --------------------------------------------------------


def test_every_environment_setting_is_documented_in_env_example() -> None:
    """A deployment sets eight-ish variables; which eight must not be folklore.

    `.env.example` is the single list. This pins it to what the app actually
    reads, so a new environment-only setting cannot land undocumented and be
    discovered one outage at a time.
    """
    documented = _ENV_EXAMPLE.read_text(encoding="utf-8")
    missing = sorted(
        report.env_var
        for report in diag.environment_reports(Settings(_env_file=None))
        if report.env_var
        and not re.search(rf"\b{re.escape(report.env_var)}\b", documented)
    )
    assert missing == [], missing


def test_there_is_no_second_connection_for_a_deployment_to_get_wrong() -> None:
    """The mistake a deployment used to be most likely to make, removed (#0304).

    #0218 and #0215 both turned on one setting: the agent's read-only DSN, which
    was not implied by the application database and was therefore the thing a
    deployment configured half of. There is no such setting now — the agent
    opens the application's own database read-only — so the mistake is not
    documented, it is impossible.
    """
    settings = Settings(_env_file=None, database_url="sqlite+aiosqlite:///midinero.db")
    assert not hasattr(settings, "agent_database_url")
    assert not any(
        report.env_var == "MIDINERO_AGENT_DATABASE_URL"
        for report in diag.environment_reports(settings)
    )
