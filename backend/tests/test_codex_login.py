"""Owned-home device sign-in through an isolated fake Codex CLI (#0355)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from pathlib import Path

import httpx
import pytest
from sqlalchemy import delete

import app.config as config_module
from app import codex_login, codex_profile, codex_refresh
from app.db import SessionFactory
from app.main import app
from app.models import ApplicationSettings

FAKE_CLI = Path(__file__).parent / "fixtures" / "fake_codex.py"
FAKE_CODE = "FAKE-C0DE1"
FAKE_URL = "https://auth.example.test/codex/device"
READ_ONLY = {"X-Tailscale-User-LoginName": "guest@example.com"}


@pytest.fixture
async def owned_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MIDINERO_APP_DIR", str(tmp_path))
    monkeypatch.setattr(
        config_module.settings,
        "identity_roles",
        "guest@example.com=ReadOnly",
    )
    supervisor = codex_login.LoginSupervisor(
        cli=str(FAKE_CLI),
        environ={
            "MIDINERO_APP_DIR": str(tmp_path),
            "HOME": str(tmp_path),
            "PATH": os.environ.get("PATH", os.defpath),
            "MIDINERO_DATABASE_URL": "synthetic-secret-never-in-child",
            **{
                key: os.environ[key]
                for key in ("SystemRoot", "WINDIR", "TEMP", "TMP")
                if key in os.environ
            },
        },
    )
    if os.name == "nt":
        # CreateProcess cannot use the fixture's Unix shebang.
        monkeypatch.setattr(
            supervisor, "_argv", lambda *args: [sys.executable, str(FAKE_CLI), *args]
        )
    monkeypatch.setattr(codex_login, "supervisor", lambda: supervisor)
    async with SessionFactory() as session:
        await session.execute(delete(ApplicationSettings))
        await session.commit()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        enabled = await client.patch(
            "/api/settings/application", json={"codex_home_owned": True}
        )
        assert enabled.status_code == 200, enabled.text
        yield client, tmp_path, supervisor
    await supervisor.shutdown()
    await codex_refresh.stop()
    async with SessionFactory() as session:
        await session.execute(delete(ApplicationSettings))
        await session.commit()


async def _until(predicate) -> None:
    deadline = asyncio.get_running_loop().time() + 5
    while not await predicate():
        assert asyncio.get_running_loop().time() < deadline
        await asyncio.sleep(0.02)


def test_cli_environment_cannot_use_the_external_home(tmp_path: Path) -> None:
    owned = tmp_path / "owned"
    external = tmp_path / "external"
    result = codex_login.cli_environment(
        owned,
        {"HOME": str(external), "PATH": os.defpath, "OPENAI_API_KEY": "synthetic"},
    )
    assert result["CODEX_HOME"] == str(owned)
    assert result["HOME"] == str(owned)
    assert "OPENAI_API_KEY" not in result


async def test_device_code_is_one_time_and_next_call_sees_login(
    owned_client, caplog: pytest.LogCaptureFixture
) -> None:
    client, app_dir, _ = owned_client
    caplog.set_level(logging.DEBUG)
    started = await client.post("/api/settings/codex/login")
    assert started.status_code == 200
    assert started.headers["cache-control"] == "no-store"
    assert started.json()["verification_url"] == FAKE_URL
    assert started.json()["user_code"] == FAKE_CODE
    pending = await client.get("/api/settings/codex/status")
    assert pending.json()["state"] == "pending"
    assert FAKE_CODE not in pending.text and FAKE_URL not in pending.text
    (app_dir / "codex" / "fake-approve").touch()

    async def signed_in() -> bool:
        return (await client.get("/api/settings/codex/status")).json()[
            "state"
        ] == "signed_in"

    await _until(signed_in)
    assert codex_profile.load().provider is not None
    status = await client.get("/api/settings/codex/status")
    assert "account_id" not in status.text and "email" not in status.text
    assert all(FAKE_CODE not in record.getMessage() for record in caplog.records)


async def test_single_flight_cancel_and_mode_switch(owned_client) -> None:
    client, app_dir, _ = owned_client
    first, second = await asyncio.gather(
        client.post("/api/settings/codex/login"),
        client.post("/api/settings/codex/login"),
    )
    assert sorted((first.status_code, second.status_code)) == [200, 409]
    off = await client.patch(
        "/api/settings/application", json={"codex_home_owned": False}
    )
    assert off.status_code == 200
    assert not (app_dir / "codex" / "auth.json").exists()
    assert (await client.post("/api/settings/codex/login")).status_code == 409
    assert (await client.delete("/api/settings/codex/login")).status_code == 409
    assert (await client.get("/api/settings/codex/status")).status_code == 409


async def test_sign_out_and_admin_gate(owned_client) -> None:
    client, app_dir, _ = owned_client
    for method, path in (
        ("GET", "/api/settings/codex/status"),
        ("POST", "/api/settings/codex/login"),
        ("DELETE", "/api/settings/codex/login"),
    ):
        assert (
            await client.request(method, path, headers=READ_ONLY)
        ).status_code == 403
    assert (await client.post("/api/settings/codex/login")).status_code == 200
    (app_dir / "codex" / "fake-approve").touch()

    async def signed_in() -> bool:
        return (await client.get("/api/settings/codex/status")).json()[
            "state"
        ] == "signed_in"

    await _until(signed_in)
    assert (await client.delete("/api/settings/codex/login")).json()[
        "state"
    ] == "signed_out"
    assert not (app_dir / "codex" / "auth.json").exists()
    invocations = (
        (app_dir / "codex" / "fake-invocations.jsonl").read_text().splitlines()
    )
    for line in invocations:
        names = set(json.loads(line)["env"])
        assert "MIDINERO_DATABASE_URL" not in names


async def test_unrecognised_output_fails_without_echoing_it(
    owned_client,
) -> None:
    client, app_dir, supervisor = owned_client
    (app_dir / "codex").mkdir(exist_ok=True)
    (app_dir / "codex" / "fake-mode").write_text("garbage")
    supervisor._output_timeout = 0.2
    response = await client.post("/api/settings/codex/login")
    assert response.status_code == 503
    assert "recognises" in response.json()["detail"]
    assert "Something changed upstream" not in response.text


async def test_version_mismatch_is_a_sanitized_failure(owned_client) -> None:
    client, app_dir, _ = owned_client
    (app_dir / "codex").mkdir(exist_ok=True)
    (app_dir / "codex" / "fake-mode").write_text("wrong-version")
    response = await client.post("/api/settings/codex/login")
    assert response.status_code == 503
    assert "version does not match" in response.json()["detail"]
    assert "0.0.0" not in response.text


async def test_expiry_and_shutdown_stop_the_fake_cli(owned_client) -> None:
    _, app_dir, supervisor = owned_client
    (app_dir / "codex").mkdir(exist_ok=True)
    (app_dir / "codex" / "fake-mode").write_text("hang")
    await supervisor.start(timeout=0.15)

    async def expired() -> bool:
        return supervisor.progress().state == "failed"

    await _until(expired)
    assert "expired" in (supervisor.progress().reason or "")
    await supervisor.start(timeout=10)
    await supervisor.shutdown()
    assert supervisor.progress().state == "signed_out"


async def test_selecting_custom_source_cancels_device_attempt(owned_client) -> None:
    client, _, supervisor = owned_client
    started = await client.post("/api/settings/codex/login")
    assert started.status_code == 200
    created = await client.post(
        "/api/settings/providers",
        json={
            "name": "Synthetic",
            "base_url": "https://provider.example.test/v1",
            "wire_api": "chat",
            "models": {"chat": "synthetic-model"},
            "efforts": {},
        },
    )
    assert created.status_code == 201
    endpoint_id = created.json()["id"]
    selected = await client.put(
        "/api/settings/provider-selection", json={"source": endpoint_id}
    )
    assert selected.status_code == 200
    assert supervisor.progress().state == "signed_out"
    blocked = await client.post("/api/settings/codex/login")
    assert blocked.status_code == 409
    settings_response = await client.get("/api/settings/application")
    owned = next(
        item
        for item in settings_response.json()["settings"]
        if item["name"] == "codex_home_owned"
    )
    assert owned["value"] is True
