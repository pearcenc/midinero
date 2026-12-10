"""Custom endpoint metadata and separate private token store (#0358)."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import httpx
import pytest
from sqlalchemy import delete

import app.config as config_module
from app import (
    codex_refresh,
    config_diagnostics,
    llm,
    model_catalog,
    model_sources,
    runtime_settings,
    settings_file,
    web_search,
)
from app.db import SessionFactory
from app.main import app
from app.models import ApplicationSettings

READ_ONLY = {"X-Tailscale-User-LoginName": "viewer@example.test"}
FAKE_TOKEN = "synthetic-secret-for-test-only"


@pytest.fixture
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MIDINERO_APP_DIR", str(tmp_path))
    monkeypatch.setattr(
        config_module.settings, "identity_roles", "viewer@example.test=ReadOnly"
    )
    async with SessionFactory() as session:
        await session.execute(delete(ApplicationSettings))
        await session.commit()
    model_sources.reset()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
        yield api, tmp_path
    await codex_refresh.stop()
    model_sources.reset()
    runtime_settings.reset()
    async with SessionFactory() as session:
        await session.execute(delete(ApplicationSettings))
        await session.commit()


def _body(url: str = "https://api.example.test/v1") -> dict[str, object]:
    return {
        "name": "Example",
        "base_url": url,
        "wire_api": "chat",
        "models": {"chat": "example-chat"},
        "efforts": {},
    }


async def test_metadata_and_token_have_separate_read_contracts(client) -> None:
    api, app_dir = client
    created = await api.post("/api/settings/providers", json=_body())
    assert created.status_code == 201, created.text
    endpoint_id = created.json()["id"]
    saved = await api.put(
        f"/api/settings/providers/{endpoint_id}/token", json={"token": FAKE_TOKEN}
    )
    assert saved.status_code == 200
    assert saved.json() == {"token_configured": True}
    listing = await api.get("/api/settings/providers")
    assert listing.status_code == 200
    assert listing.json()["endpoints"][0]["token_configured"] is True
    assert FAKE_TOKEN not in listing.text
    selected = await api.put(
        "/api/settings/provider-selection", json={"source": endpoint_id}
    )
    assert selected.status_code == 200
    assert selected.json()["active_source"] == endpoint_id
    assert FAKE_TOKEN not in selected.text
    token_path = app_dir / "provider_tokens" / endpoint_id
    assert token_path.read_text() == FAKE_TOKEN
    if os.name != "nt":
        assert stat.S_IMODE(token_path.stat().st_mode) == 0o600
    stored = settings_file.values()
    assert stored["active_model_source"] == endpoint_id
    assert FAKE_TOKEN not in settings_file.path().read_text()
    assert json.loads(stored["custom_model_sources"])[endpoint_id]["name"] == "Example"
    async with SessionFactory() as session:
        model_sources.reset()
        await runtime_settings.load(session)
        restored = model_sources.resolve().provider
        assert restored is not None
        assert restored.provider_id == f"midinero:{endpoint_id}"
        assert restored.credential == FAKE_TOKEN
    cleared = await api.delete(f"/api/settings/providers/{endpoint_id}/token")
    assert cleared.status_code == 200
    assert cleared.json() == {"token_configured": False}
    assert not token_path.exists()
    removed = await api.delete(f"/api/settings/providers/{endpoint_id}")
    assert removed.status_code == 200
    assert removed.json()["active_source"] == "codex"


@pytest.mark.parametrize(
    "url",
    [
        "http://api.example.test/v1",
        "https://user:pass@api.example.test/v1",
        "https://api.example.test/v1?key=secret",
        "file:///tmp/model",
    ],
)
async def test_invalid_url_does_not_save(client, url: str) -> None:
    api, _ = client
    response = await api.post("/api/settings/providers", json=_body(url))
    assert response.status_code == 422
    listing = await api.get("/api/settings/providers")
    assert listing.json()["endpoints"] == []


async def test_local_http_is_explicitly_allowed(client) -> None:
    api, _ = client
    response = await api.post(
        "/api/settings/providers", json=_body("http://127.0.0.1:8765/v1")
    )
    assert response.status_code == 201


async def test_metadata_validation_does_not_echo_accidental_token(client) -> None:
    api, _ = client
    response = await api.post(
        "/api/settings/providers", json={**_body(), "token": FAKE_TOKEN}
    )
    assert response.status_code == 422
    assert FAKE_TOKEN not in response.text


async def test_read_only_cannot_read_or_write_provider_configuration(client) -> None:
    api, _ = client
    created = await api.post("/api/settings/providers", json=_body())
    endpoint_id = created.json()["id"]
    requests = [
        ("GET", "/api/settings/providers", None),
        ("POST", "/api/settings/providers", _body()),
        ("PUT", f"/api/settings/providers/{endpoint_id}", _body()),
        ("DELETE", f"/api/settings/providers/{endpoint_id}", None),
        ("PUT", f"/api/settings/providers/{endpoint_id}/token", {"token": FAKE_TOKEN}),
        ("DELETE", f"/api/settings/providers/{endpoint_id}/token", None),
        ("PUT", "/api/settings/provider-selection", {"source": endpoint_id}),
    ]
    for method, path, body in requests:
        response = await api.request(method, path, headers=READ_ONLY, json=body)
        assert response.status_code == 403, (method, path, response.text)


async def test_token_write_failure_keeps_old_credential(client) -> None:
    api, app_dir = client
    endpoint_id = (await api.post("/api/settings/providers", json=_body())).json()["id"]
    path = app_dir / "provider_tokens" / endpoint_id
    await api.put(
        f"/api/settings/providers/{endpoint_id}/token", json={"token": FAKE_TOKEN}
    )
    invalid = await api.put(
        f"/api/settings/providers/{endpoint_id}/token", json={"token": "bad\nvalue"}
    )
    assert invalid.status_code == 422
    assert path.read_text() == FAKE_TOKEN
    malformed = await api.put(
        f"/api/settings/providers/{endpoint_id}/token",
        json={"token": [FAKE_TOKEN]},
    )
    assert malformed.status_code == 422
    assert FAKE_TOKEN not in malformed.text
    assert path.read_text() == FAKE_TOKEN


async def test_changing_url_requires_removing_its_existing_token(client) -> None:
    api, _ = client
    endpoint_id = (await api.post("/api/settings/providers", json=_body())).json()["id"]
    await api.put(
        f"/api/settings/providers/{endpoint_id}/token", json={"token": FAKE_TOKEN}
    )
    changed = await api.put(
        f"/api/settings/providers/{endpoint_id}",
        json=_body("https://different.example.test/v1"),
    )
    assert changed.status_code == 409
    assert FAKE_TOKEN not in changed.text
    listing = (await api.get("/api/settings/providers")).json()
    assert listing["endpoints"][0]["base_url"] == "https://api.example.test/v1"


async def test_model_save_uses_available_catalog(
    client, monkeypatch: pytest.MonkeyPatch
) -> None:
    api, _ = client
    endpoint_id = (await api.post("/api/settings/providers", json=_body())).json()["id"]
    await api.put(
        f"/api/settings/providers/{endpoint_id}/token", json={"token": FAKE_TOKEN}
    )

    async def catalog(*_args, **_kwargs):
        return model_catalog.ModelCatalog(
            models=(model_catalog.ModelOption("other-chat", "other-chat"),),
            source="synthetic",
            by_id={"other-chat": model_catalog.ModelOption("other-chat", "other-chat")},
        )

    monkeypatch.setattr(model_catalog, "fetch", catalog)
    invalid = await api.put(f"/api/settings/providers/{endpoint_id}", json=_body())
    assert invalid.status_code == 422
    assert "chat model" in invalid.text


async def test_failed_endpoint_delete_restores_token(
    client, monkeypatch: pytest.MonkeyPatch
) -> None:
    api, app_dir = client
    endpoint_id = (await api.post("/api/settings/providers", json=_body())).json()["id"]
    await api.put(
        f"/api/settings/providers/{endpoint_id}/token", json={"token": FAKE_TOKEN}
    )

    def fail(*_args, **_kwargs):
        raise RuntimeError("synthetic settings failure")

    monkeypatch.setattr(settings_file, "update", fail)
    with pytest.raises(RuntimeError, match="synthetic settings failure"):
        await api.delete(f"/api/settings/providers/{endpoint_id}")
    assert (app_dir / "provider_tokens" / endpoint_id).read_text() == FAKE_TOKEN


async def test_three_sources_agree_across_selection_and_reload(
    client, monkeypatch: pytest.MonkeyPatch
) -> None:
    api, app_dir = client
    external = app_dir / "external-codex"
    external.mkdir()
    (external / "auth.json").write_text(
        json.dumps({"OPENAI_API_KEY": "synthetic-external-key"})
    )
    monkeypatch.setenv("CODEX_HOME", str(external))
    owned = app_dir / "codex"
    owned.mkdir()
    (owned / "auth.json").write_text(
        json.dumps({"OPENAI_API_KEY": "synthetic-owned-key"})
    )
    assert llm.resolve().provider is not None
    assert llm.resolve().provider.credential == "synthetic-external-key"
    assert web_search.unavailable_reason() is None
    toggled = await api.patch(
        "/api/settings/application", json={"codex_home_owned": True}
    )
    assert toggled.status_code == 200
    assert llm.resolve().provider is not None
    assert llm.resolve().provider.credential == "synthetic-owned-key"

    endpoint_id = (await api.post("/api/settings/providers", json=_body())).json()["id"]
    await api.put(
        f"/api/settings/providers/{endpoint_id}/token", json={"token": FAKE_TOKEN}
    )
    selected = await api.put(
        "/api/settings/provider-selection", json={"source": endpoint_id}
    )
    assert selected.status_code == 200
    assert llm.resolve().provider is not None
    assert llm.resolve().provider.credential == FAKE_TOKEN
    assert llm.route_for("chat").model == "example-chat"
    assert "custom model endpoints" in (web_search.unavailable_reason() or "")

    async def catalog(*_args, **_kwargs):
        option = model_catalog.ModelOption("example-chat", "example-chat")
        return model_catalog.ModelCatalog(
            models=(option,), source="synthetic", by_id={option.id: option}
        )

    monkeypatch.setattr(model_catalog, "fetch", catalog)
    picker = await api.get("/api/settings/models")
    assert picker.json()["source_kind"] == "custom"
    assert picker.json()["defaults"]["chat_model"] == "example-chat"
    reports = {report.name: report for report in config_diagnostics._provider_reports()}
    assert reports["codex_provider"].value == "Custom endpoint (chat)"
    assert FAKE_TOKEN not in repr(reports)

    model_sources.reset()
    runtime_settings.reset()
    async with SessionFactory() as session:
        await runtime_settings.load(session)
    assert model_sources.current().active == endpoint_id
    assert llm.resolve().provider is not None
    assert llm.resolve().provider.credential == FAKE_TOKEN
    back = await api.put("/api/settings/provider-selection", json={"source": "codex"})
    assert back.status_code == 200
    picker_back = await api.get("/api/settings/models")
    assert picker_back.json()["source_kind"] == "codex"
    assert llm.resolve().provider is not None
    assert llm.resolve().provider.credential == "synthetic-owned-key"
    assert (external / "auth.json").exists()
    assert (app_dir / "provider_tokens" / endpoint_id).exists()
