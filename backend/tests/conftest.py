"""Shared test fixtures and repo-level path setup for the backend suite."""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

# Make the repo-level gate scripts importable so tests can exercise their pure
# logic (e.g. check_cooldown.check, parse_allowlist) without subprocess/network.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = _REPO_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from disposable_db import (  # noqa: E402
    DISPOSABLE_ONLY_VARIABLE,
    DISPOSABLE_SUFFIX,
    SETTINGS_SUFFIX,
    require_disposable,
    require_disposable_settings,
)

# Its second half (#0425): nor the settings file somebody uses. Without this a
# test that changes an app-wide setting would write `<app dir>/settings.json`,
# which in a checkout is the developer's own. Each test then gets its own file
# (`_own_settings_file` below); this one covers import-time and subprocess use.
if not os.environ.get("MIDINERO_SETTINGS_FILE"):
    _SUITE_SETTINGS = Path(tempfile.mkdtemp(prefix="midinero-settings-"))
    os.environ["MIDINERO_SETTINGS_FILE"] = str(
        _SUITE_SETTINGS / f"suite{SETTINGS_SUFFIX}"
    )
    atexit.register(lambda: shutil.rmtree(_SUITE_SETTINGS, ignore_errors=True))
require_disposable_settings(os.environ["MIDINERO_SETTINGS_FILE"])

# And no test backs up or restores a database somebody uses (#0452): under this
# variable `app.backup` copies only `*.test.db` files, in this process and in
# every subprocess a test starts.
os.environ[DISPOSABLE_ONLY_VARIABLE] = "1"

# The one rule that survived the four-database model (#0301): a test must never
# open the database somebody uses. The integration modules empty tables in an
# autouse fixture, so this is checked once, here, at collection — before
# anything is deleted — rather than by each module remembering to.
#
# `scripts/disposable_db.py` owns the rule; the shell runners check the same
# function before they create anything.
_CONFIGURED_DATABASE = os.environ.get("MIDINERO_DATABASE_URL")
if _CONFIGURED_DATABASE:
    require_disposable(_CONFIGURED_DATABASE)
else:
    # **A bare `pytest` runs the whole suite.** The database-backed tests were a
    # separate category only because they needed a server somebody had started;
    # a file needs nobody, so when no database is configured this makes one and
    # migrates it. `scripts/run-backend-tests.sh` still sets the variable, so
    # the gate is unchanged — this is what makes running one integration module
    # by hand work (#0301, #0300).
    _OWN_DATABASE = (
        Path(tempfile.mkdtemp(prefix="midinero-suite-")) / f"suite{DISPOSABLE_SUFFIX}"
    )
    os.environ["MIDINERO_DATABASE_URL"] = f"sqlite+aiosqlite:///{_OWN_DATABASE}"
    subprocess.run(
        [sys.executable, "-m", "app.migrate"],
        cwd=_REPO_ROOT / "backend",
        env={**os.environ, "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        check=True,
        capture_output=True,
    )
    atexit.register(lambda: shutil.rmtree(_OWN_DATABASE.parent, ignore_errors=True))

# No test reads the user's Codex profile, let alone calls a model with its
# credential (#0326): CODEX_HOME points at an empty directory unless a test
# writes a fixture profile there with `codex_configured`.
_EMPTY_CODEX_HOME = Path(tempfile.mkdtemp(prefix="midinero-codex-"))
os.environ["CODEX_HOME"] = str(_EMPTY_CODEX_HOME)
atexit.register(lambda: shutil.rmtree(_EMPTY_CODEX_HOME, ignore_errors=True))

# Importing ``app.models`` is what populates ``Base.metadata``, which
# ``_DELETE_ORDER`` below reads. It must come *after* the block above: importing
# it reads ``app.config``, which resolves the database URL once.
from app import models, runtime_settings  # noqa: E402,F401
from app.db import Base  # noqa: E402

#: Every table, children before parents. Foreign keys are enforced on SQLite
#: since #0303, so a cleanup fixture that deletes a parent before its children
#: fails — which is the pragma doing its job, not a fixture to work around.
_DELETE_ORDER: dict[str, int] = {
    table.name: index
    for index, table in enumerate(reversed(Base.metadata.sorted_tables))
}


async def delete_tables(session: Any, tables: Iterable[str]) -> None:
    """Empty *tables* in foreign-key dependency order, children first.

    A test module names the tables it wants gone; this decides the order from
    the schema rather than from whoever edited the list last.
    """
    from sqlalchemy import text as sa_text  # noqa: PLC0415

    for name in sorted(tables, key=lambda table: _DELETE_ORDER[table]):
        await session.execute(sa_text(f"DELETE FROM {name}"))


_CHECKOUT_SETTINGS = _REPO_ROOT / "settings.json"
_CHECKOUT_SETTINGS_BEFORE = _CHECKOUT_SETTINGS.exists()


@pytest.fixture(autouse=True, scope="session")
def _checkout_settings_untouched() -> Iterator[None]:
    """Backstop for the rule above: the suite never creates the checkout's file."""
    yield
    if not _CHECKOUT_SETTINGS_BEFORE and _CHECKOUT_SETTINGS.exists():
        pytest.fail(f"a test created {_CHECKOUT_SETTINGS}; pass it a *.test.json")


@pytest.fixture(autouse=True)
def _own_settings_file(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Every test writes its own fresh ``*.test.json`` settings file (#0425)."""
    from app import settings_file  # noqa: PLC0415
    from app.config import settings  # noqa: PLC0415

    path = tmp_path_factory.mktemp("settings") / f"settings{SETTINGS_SUFFIX}"
    require_disposable_settings(path)
    monkeypatch.setenv("MIDINERO_SETTINGS_FILE", str(path))
    monkeypatch.setattr(settings, "settings_file", str(path))
    settings_file.clear_cache()
    return path


@pytest.fixture(autouse=True)
def _clean_stored_settings() -> Iterator[None]:
    """Every test starts and ends on the built-in stored-settings defaults.

    The snapshot in :mod:`app.runtime_settings` is process-global by design — it
    is what lets :mod:`app.clock` stay synchronous — so a test that installs one
    would otherwise leak it into every test that runs after it.
    """
    runtime_settings.reset()
    yield
    runtime_settings.reset()


@pytest.fixture(autouse=True)
def _offline_model_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test fetches a real model list (#0330): an unmocked fetch gets a 503.

    A test that wants a list passes its own ``transport`` to the fetch.
    """
    import httpx2  # noqa: PLC0415

    from app import model_catalog  # noqa: PLC0415

    real = model_catalog.fetch
    offline = httpx2.MockTransport(lambda request: httpx2.Response(503))

    async def fetch(
        provider: Any, *, home: Path, transport: Any = None
    ) -> model_catalog.ModelCatalog:
        return await real(provider, home=home, transport=transport or offline)

    monkeypatch.setattr(model_catalog, "fetch", fetch)
    model_catalog.clear_cache()


@pytest.fixture
def stored_settings() -> Iterator[Any]:
    """Install stored settings for one test: ``stored_settings(model="x")``."""

    def install(**overrides: Any) -> runtime_settings.RuntimeSettings:
        snapshot = replace(runtime_settings.DEFAULTS, **overrides)
        runtime_settings.install(snapshot)
        return snapshot

    yield install
    runtime_settings.reset()


CODEX_TEST_MODEL = "gpt-test-model"
CODEX_TEST_KEY = "sk-test-not-real"

# One fixture profile (API-key mode) for the whole suite, never modified.
_FIXTURE_CODEX_HOME = Path(tempfile.mkdtemp(prefix="midinero-codex-fixture-"))
(_FIXTURE_CODEX_HOME / "config.toml").write_text(
    f'model = "{CODEX_TEST_MODEL}"\n', encoding="utf-8"
)
(_FIXTURE_CODEX_HOME / "auth.json").write_text(
    f'{{"OPENAI_API_KEY": "{CODEX_TEST_KEY}"}}', encoding="utf-8"
)
atexit.register(lambda: shutil.rmtree(_FIXTURE_CODEX_HOME, ignore_errors=True))


def configure_codex(monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point CODEX_HOME at the fixture profile for one test; returns it."""
    monkeypatch.setenv("CODEX_HOME", str(_FIXTURE_CODEX_HOME))
    return _FIXTURE_CODEX_HOME


@pytest.fixture
def codex_configured(monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fixture Codex profile (API-key mode) for one test; returns its home."""
    return configure_codex(monkeypatch)


@pytest.fixture
def no_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub the occurrence-override repository for DB-free service tests.

    Those tests fake each repository call they reach; this supplies the override
    calls (#0318) as a series with no overrides.
    """
    from app import repositories as repo  # noqa: PLC0415

    async def _none(*_args: Any, **_kwargs: Any) -> None:
        return None

    async def _empty_list(*_args: Any, **_kwargs: Any) -> list[Any]:
        return []

    async def _empty_map(*_args: Any, **_kwargs: Any) -> dict[Any, Any]:
        return {}

    monkeypatch.setattr(repo, "list_overrides", _empty_list)
    monkeypatch.setattr(repo, "override_amounts", _empty_map)
    monkeypatch.setattr(repo, "get_occurrence_override", _none)
    monkeypatch.setattr(repo, "delete_overrides", _none)


def system_subprocess_environment() -> dict[str, str]:
    """Start a test child with OS paths and no developer toolchain settings."""
    if os.name != "nt":
        return {"PATH": "/usr/bin:/bin"}
    system_root = os.environ["SYSTEMROOT"]
    return {
        "SYSTEMROOT": system_root,
        "PATH": str(Path(system_root) / "System32"),
        **{key: os.environ[key] for key in ("TEMP", "TMP") if key in os.environ},
    }
