"""Owned-home token refresh with synthetic credentials and a fake CLI (#0356)."""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

from app import codex_refresh, runtime_settings

NOW = dt.datetime(2026, 10, 13, 12, tzinfo=dt.UTC)


def _auth(expiry: dt.datetime, suffix: str = "one") -> str:
    claims = (
        base64.urlsafe_b64encode(json.dumps({"exp": int(expiry.timestamp())}).encode())
        .decode()
        .rstrip("=")
    )
    return json.dumps(
        {
            "auth_mode": "chatgpt",
            "tokens": {
                "access_token": f"e30.{claims}.sig",
                "refresh_token": f"synthetic-{suffix}",
                "account_id": "synthetic-account",
            },
        }
    )


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("MIDINERO_APP_DIR", str(tmp_path))
    runtime_settings.install(runtime_settings.RuntimeSettings(codex_home_owned=True))
    path = tmp_path / "codex"
    path.mkdir()
    yield path
    codex_refresh.reset()
    runtime_settings.reset()


def _refresher(
    home: Path,
    calls: list[tuple[list[str], Mapping[str, str]]],
    *,
    new_expiry: dt.datetime | None,
) -> codex_refresh.TokenRefresher:
    async def runner(argv: list[str], env: Mapping[str, str]) -> int:
        calls.append((argv, dict(env)))
        if new_expiry is not None:
            Path(env["CODEX_HOME"], "auth.json").write_text(_auth(new_expiry, "two"))
        return 0

    return codex_refresh.TokenRefresher(
        cli=sys.executable,
        environ={
            "MIDINERO_APP_DIR": str(home.parent),
            "HOME": str(home.parent),
            "PATH": os.environ.get("PATH", os.defpath),
        },
        clock=lambda: NOW,
        runner=runner,
    )


def test_schedule() -> None:
    assert not codex_refresh.refresh_due(NOW + dt.timedelta(minutes=10), NOW)
    assert codex_refresh.refresh_due(NOW + dt.timedelta(minutes=3), NOW)
    assert (
        codex_refresh.seconds_until_next(
            NOW + dt.timedelta(minutes=10), NOW, failed=False
        )
        == 360
    )
    assert (
        codex_refresh.seconds_until_next(
            NOW + dt.timedelta(minutes=3), NOW, failed=True
        )
        == 30
    )


async def test_due_token_is_replaced_atomically(home: Path) -> None:
    auth = home / "auth.json"
    auth.write_text(_auth(NOW + dt.timedelta(minutes=3)))
    old_inode = auth.stat().st_ino
    calls: list[tuple[list[str], Mapping[str, str]]] = []
    result = await _refresher(
        home, calls, new_expiry=NOW + dt.timedelta(days=1)
    ).refresh_if_due()
    assert result.outcome == "refreshed"
    assert auth.stat().st_ino != old_inode
    assert json.loads(auth.read_text())["tokens"]["refresh_token"] == "synthetic-two"
    assert len(calls) == 1
    argv, env = calls[0]
    assert argv[1:] == ["debug", "models"]
    assert Path(env["CODEX_HOME"]).parent == home
    assert Path(env["CODEX_HOME"]) != home
    expected_environment = {"CODEX_HOME", "HOME", "PATH"}
    if os.name == "nt":
        expected_environment.add("USERPROFILE")
    assert set(env) == expected_environment
    assert not any(path.name.startswith(".refresh-") for path in home.iterdir())


async def test_not_due_and_no_login_do_not_invoke_cli(home: Path) -> None:
    calls: list[tuple[list[str], Mapping[str, str]]] = []
    worker = _refresher(home, calls, new_expiry=NOW + dt.timedelta(days=1))
    assert (await worker.refresh_if_due()).outcome == "signed_out"
    (home / "auth.json").write_text(_auth(NOW + dt.timedelta(days=1)))
    assert (await worker.refresh_if_due()).outcome == "not_due"
    assert calls == []


async def test_endpoint_failure_does_not_replace_live_auth(home: Path) -> None:
    original = _auth(NOW + dt.timedelta(minutes=3))
    (home / "auth.json").write_text(original)
    result = await _refresher(home, [], new_expiry=None).refresh_if_due()
    assert result.outcome == "failed"
    assert result.reason == "the token endpoint did not issue a new token"
    assert (home / "auth.json").read_text() == original
    assert "synthetic-one" not in repr(result)


async def test_second_process_cannot_spend_same_refresh_token(home: Path) -> None:
    (home / "auth.json").write_text(_auth(NOW + dt.timedelta(minutes=3)))
    calls: list[tuple[list[str], Mapping[str, str]]] = []
    with codex_refresh._locked(home) as held:
        assert held
        result = await _refresher(
            home, calls, new_expiry=NOW + dt.timedelta(days=1)
        ).refresh_if_due()
    assert result.outcome == "busy"
    assert calls == []


async def test_disabled_mode_never_reads_external_home(home: Path) -> None:
    (home / "auth.json").write_text(_auth(NOW + dt.timedelta(minutes=3)))
    runtime_settings.reset()
    calls: list[tuple[list[str], Mapping[str, str]]] = []
    result = await _refresher(
        home, calls, new_expiry=NOW + dt.timedelta(days=1)
    ).refresh_if_due()
    assert result.outcome == "signed_out"
    assert calls == []


async def test_worker_start_is_singleton_and_stop_cancels(home: Path) -> None:
    first = codex_refresh.start(owned=True)
    assert first is not None
    assert codex_refresh.start(owned=True) is first
    await codex_refresh.stop()
    assert first.done()
    assert codex_refresh.start(owned=False) is None


async def test_loop_retries_before_expiry(home: Path) -> None:
    (home / "auth.json").write_text(_auth(NOW + dt.timedelta(minutes=10)))
    now = NOW
    slept: list[float] = []
    calls: list[tuple[list[str], Mapping[str, str]]] = []

    def clock() -> dt.datetime:
        return now

    async def sleep(seconds: float) -> None:
        nonlocal now
        slept.append(seconds)
        now += dt.timedelta(seconds=seconds)
        if len(slept) == 2:
            raise asyncio.CancelledError

    worker = _refresher(home, calls, new_expiry=NOW + dt.timedelta(days=1))
    worker._clock = clock
    worker._sleep = sleep
    with pytest.raises(asyncio.CancelledError):
        await worker.run()
    assert slept == [360, 600]
    assert len(calls) == 1
