"""``python -m app.serve`` binds what the configuration decided (story #0307)."""

from __future__ import annotations

from typing import Any

import pytest

from app import serve


def test_desktop_port_comes_from_the_settings_file(_own_settings_file):
    """Read before any backend serves, from the file alone (#0425)."""
    from app import settings_file

    assert not _own_settings_file.exists()
    assert serve.desktop_port() == 0
    assert _own_settings_file.is_file()
    settings_file.update({"desktop_port": 8123})
    assert serve.desktop_port() == 8123


def test_desktop_port_runs_with_no_database(tmp_path, _own_settings_file):
    """``--desktop-port`` works before migration, in a process of its own."""
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path

    _own_settings_file.write_text(json.dumps({"desktop_port": 8124}))
    environment = {
        **os.environ,
        "MIDINERO_DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path / 'none.test.db'}",
        "MIDINERO_SETTINGS_FILE": str(_own_settings_file),
    }
    completed = subprocess.run(
        [sys.executable, "-m", "app.serve", "--desktop-port"],
        cwd=Path(serve.__file__).resolve().parents[1],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "8124"
    assert not (tmp_path / "none.test.db").exists()


def test_it_serves_the_configured_bind(monkeypatch: pytest.MonkeyPatch) -> None:
    """The point of the module: no host or port is spelled anywhere else.

    The container entrypoint used to pass its own ``uvicorn --host``, which
    could disagree with the value ``app/bind.py`` validated. A setting cannot.
    """
    captured: dict[str, Any] = {}

    def fake_run(server: serve.AppServer) -> None:
        captured.update(
            target=server.config.app, host=server.config.host, port=server.config.port
        )

    monkeypatch.setattr(serve.AppServer, "run", fake_run)
    monkeypatch.setattr(serve.settings, "host", "127.0.0.1")
    monkeypatch.setattr(serve.settings, "port", 8123)

    serve.main()

    from app.main import app

    assert captured == {"target": app, "host": "127.0.0.1", "port": 8123}
