"""The one rule that survived the four-database model (story #0301).

`scripts/lib/db.sh::db_require_not_prod` answered "which server am I about to
touch" with a host check. There is no server now, so the same rule is a path
check — and it is worth more tests than the old one had, because it is the only
thing standing between a test run and somebody's ledger.

The rule is deliberately about the file's **name**, not its directory: a
directory rule admits a real database somebody moved, and depends on a `TMPDIR`
the caller controls.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import run_tests
from disposable_db import (
    DISPOSABLE_SUFFIX,
    SETTINGS_SUFFIX,
    NotDisposableError,
    database_path,
    is_disposable,
    is_disposable_settings,
    main,
    require_disposable,
    require_disposable_settings,
)

APPLICATION_DATABASE = "sqlite+aiosqlite:///midinero.db"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "sqlite+aiosqlite:////tmp/midinero-backend.test.db",
            "/tmp/midinero-backend.test.db",
        ),
        ("sqlite+aiosqlite:///relative.test.db", "relative.test.db"),
        ("sqlite+aiosqlite:///midinero.db", "midinero.db"),
        ("sqlite:///./nested/dir/x.test.db", "nested/dir/x.test.db"),
        ("sqlite+aiosqlite:///with%20space.test.db", "with space.test.db"),
    ],
)
def test_the_file_a_url_names(url: str, expected: str) -> None:
    assert database_path(url) == Path(expected)


@pytest.mark.parametrize(
    "url", ["sqlite+aiosqlite:///:memory:", "sqlite://", "sqlite+aiosqlite://"]
)
def test_an_in_memory_database_names_no_file(url: str) -> None:
    assert database_path(url) is None
    assert is_disposable(url) is True


@pytest.mark.parametrize(
    "url",
    [
        "sqlite+aiosqlite:////tmp/midinero-backend.test.db",
        "sqlite+aiosqlite:///midinero-e2e.test.db",
        f"sqlite:///anything{DISPOSABLE_SUFFIX}",
    ],
)
def test_a_disposable_file_is_allowed(url: str) -> None:
    assert is_disposable(url) is True
    assert require_disposable(url) == url


@pytest.mark.parametrize(
    "url",
    [
        APPLICATION_DATABASE,
        "sqlite+aiosqlite:////Users/someone/midinero.db",
        "sqlite+aiosqlite:////tmp/midinero.test.db.backup",
        "sqlite+aiosqlite:///midinero.test.sqlite",
    ],
)
def test_anything_else_is_refused(url: str) -> None:
    assert is_disposable(url) is False
    with pytest.raises(NotDisposableError, match=DISPOSABLE_SUFFIX):
        require_disposable(url)


def test_the_refusal_names_the_file_and_the_rule() -> None:
    """A guard nobody can act on is only half a guard."""
    with pytest.raises(NotDisposableError) as excinfo:
        require_disposable(APPLICATION_DATABASE)
    message = str(excinfo.value)
    assert "midinero.db" in message
    assert DISPOSABLE_SUFFIX in message


def test_a_url_that_is_not_sqlite_at_all_is_refused() -> None:
    """A leftover PostgreSQL URL is a leftover, not a target (#0303)."""
    url = "postgresql+asyncpg://postgres:postgres@localhost:5432/midinero_test"
    assert is_disposable(url) is False
    with pytest.raises(NotDisposableError, match="one SQLite file"):
        require_disposable(url)


# ---- the shell runners' entry point -----------------------------------------


def test_the_cli_exits_zero_for_a_disposable_target() -> None:
    assert main.__module__ == "disposable_db"


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["disposable_db.py", "sqlite:///x.test.db"], 0),
        (["disposable_db.py", APPLICATION_DATABASE], 1),
        (["disposable_db.py"], 2),
        (["disposable_db.py", "a", "b"], 2),
        (["disposable_db.py", "--settings", "/tmp/x.test.json"], 0),
        (["disposable_db.py", "--settings", "/repo/settings.json"], 1),
    ],
)
def test_the_cli_exit_codes(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], expected: int
) -> None:
    """The shell runners check the exit status and nothing else."""
    monkeypatch.setattr("sys.argv", argv)
    assert main() == expected


# ---- the settings file (#0425) ----------------------------------------------


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("/tmp/run/settings.test.json", True),
        ("eval-x-settings.test.json", True),
        ("/Users/someone/Library/Application Support/midinero/settings.json", False),
        ("settings.json", False),
        ("settings.test.json.bak", False),
    ],
)
def test_a_settings_file_a_test_may_write_is_named_test_json(
    path: str, allowed: bool
) -> None:
    assert SETTINGS_SUFFIX == ".test.json"
    assert is_disposable_settings(path) is allowed
    if allowed:
        assert require_disposable_settings(path) == Path(path)
    else:
        with pytest.raises(NotDisposableError, match=r"\*\.test\.json"):
            require_disposable_settings(path)


@pytest.mark.parametrize("shared", ["DATABASE", "SETTINGS"])
def test_workspace_rejects_a_shared_override_before_reset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shared: str
) -> None:
    first = {
        "DATABASE": tmp_path / "first.test.db",
        "SETTINGS": tmp_path / "first.test.json",
    }
    second = {
        "DATABASE": tmp_path / "second.test.db",
        "SETTINGS": tmp_path / "second.test.json",
        shared: first[shared],
    }
    monkeypatch.setattr(run_tests, "run", lambda *_args, **_kwargs: None)
    for prefix, paths in (("TEST", first), ("E2E", second)):
        for kind, path in paths.items():
            monkeypatch.setenv(f"MIDINERO_{prefix}_{kind}_FILE", str(path))

    with run_tests.test_workspace("TEST"):
        for path in set(first.values()) | set(second.values()):
            path.write_text("fixture", encoding="utf-8")
        with (
            pytest.raises(RuntimeError, match="test path already reserved"),
            run_tests.test_workspace("E2E"),
        ):
            pytest.fail("the conflicting workspace started")
        for path in set(first.values()) | set(second.values()):
            assert path.read_text(encoding="utf-8") == "fixture"

    assert not list(tmp_path.glob("*.test-run"))
    assert not any(path.exists() for path in first.values())


def test_workspace_releases_overrides_on_interruption(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    database = tmp_path / "interrupted.test.db"
    settings = tmp_path / "interrupted.test.json"
    monkeypatch.setenv("MIDINERO_TEST_DATABASE_FILE", str(database))
    monkeypatch.setenv("MIDINERO_TEST_SETTINGS_FILE", str(settings))
    monkeypatch.setattr(run_tests, "run", lambda *_args, **_kwargs: None)

    with pytest.raises(KeyboardInterrupt), run_tests.test_workspace("TEST"):
        database.touch()
        settings.touch()
        raise KeyboardInterrupt

    assert not list(tmp_path.iterdir())


def test_workspace_retries_a_windows_sharing_violation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    database = tmp_path / "locked.test.db"
    monkeypatch.setenv("MIDINERO_TEST_DATABASE_FILE", str(database))
    monkeypatch.setattr(run_tests, "run", lambda *_args, **_kwargs: None)
    pauses: list[float] = []
    monkeypatch.setattr(run_tests.time, "sleep", pauses.append)
    unlink = Path.unlink

    class SharingViolation(PermissionError):
        winerror = 32

    def unlink_with_sharing_violation(path: Path, missing_ok: bool = False) -> None:
        if path == database and path.exists() and not pauses:
            raise SharingViolation("file is still open")
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink_with_sharing_violation)

    with run_tests.test_workspace("TEST"):
        database.touch()

    assert len(pauses) == 1
    assert not list(tmp_path.iterdir())
