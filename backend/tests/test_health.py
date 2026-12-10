"""Unit tests for GET /health — the only route in the foundation.

These run without a database: the route's db_ok is stubbed so the endpoint's
response shape is verified deterministically. The real-DB behaviour is covered
by the integration suite (tests/test_integration.py), which requires
MIDINERO_DATABASE_URL.
"""

from __future__ import annotations

import httpx
import pytest

import app.main as app_module
from app.main import app as fastapi_app


@pytest.fixture
async def client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as http_client:
        yield http_client


async def test_health_returns_ok_with_db_up(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _db_up() -> bool:
        return True

    monkeypatch.setattr(app_module, "db_ok", _db_up)
    resp = await client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["db_ok"] is True
    assert body["agent_sql"]["active"] == 0
    assert isinstance(body["agent_sql"]["pool_initialized"], bool)


async def test_health_reports_db_down_without_crashing(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _db_down() -> bool:
        return False

    monkeypatch.setattr(app_module, "db_ok", _db_down)
    resp = await client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["db_ok"] is False
    assert body["agent_sql"]["active"] == 0
