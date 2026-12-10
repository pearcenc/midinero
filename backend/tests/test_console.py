"""Console programs start without a console window on Windows (#0410)."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from app import codex_login, codex_refresh, console
from app.mnymoney import config as mny_config
from app.mnymoney import export

FLAG: dict[str, Any] = {"no_window": "sentinel"}


class Spawned(Exception):
    """Raised by the stand-in spawn, carrying the keywords it was given."""

    def __init__(self, kwargs: dict[str, Any]) -> None:
        super().__init__("spawned")
        self.kwargs = kwargs


def _capture(*_args: Any, **kwargs: Any) -> Any:
    raise Spawned(kwargs)


async def _spawn_kwargs(attempt: Any) -> dict[str, Any]:
    with pytest.raises(Spawned) as raised:
        await attempt
    return raised.value.kwargs


async def test_every_codex_cli_call_hides_its_window(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(console, "NO_WINDOW", FLAG)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _capture)
    supervisor = codex_login.LoginSupervisor(
        cli=sys.executable, environ={"MIDINERO_APP_DIR": str(tmp_path)}
    )
    attempts = [
        supervisor._run("login", "status"),
        supervisor._check_version(),
        codex_refresh._run_cli([sys.executable], {}),
    ]
    for attempt in attempts:
        assert (await _spawn_kwargs(attempt))["no_window"] == "sentinel"

    # The device-code sign-in: its version check passes, then the login spawns.
    async def version_ok() -> None:
        return None

    monkeypatch.setattr(supervisor, "_check_version", version_ok)
    assert (await _spawn_kwargs(supervisor.start()))["no_window"] == "sentinel"


def test_the_decoder_hides_its_window(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(export, "_NO_WINDOW", FLAG)
    monkeypatch.setattr(export, "ensure", lambda quiet=False: None)
    monkeypatch.setattr(export, "_need", lambda tool: None)
    monkeypatch.setattr(mny_config, "password", lambda: "")
    monkeypatch.setattr(subprocess, "run", _capture)
    with pytest.raises(Spawned) as raised:
        export.run(tmp_path / "file.mny", tmp_path / "out", quiet=True)
    assert raised.value.kwargs["no_window"] == "sentinel"


if sys.platform == "win32":
    _PROBE = "import ctypes; print(ctypes.windll.kernel32.GetConsoleWindow())"

    def test_a_program_started_with_the_flag_has_no_console_window() -> None:
        assert console.NO_WINDOW == {"creationflags": subprocess.CREATE_NO_WINDOW}
        assert export._NO_WINDOW == console.NO_WINDOW
        shown = subprocess.run(
            [sys.executable, "-c", _PROBE],
            capture_output=True,
            text=True,
            check=True,
            **console.NO_WINDOW,
        )
        assert shown.stdout.strip() == "0"
