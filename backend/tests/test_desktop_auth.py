"""Desktop HTTP access is private by default, with an explicit local opt-out."""

from dataclasses import replace

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

from app import runtime_settings, settings_file
from app.desktop_auth import DesktopAuthMiddleware, readiness_proof

TOKEN = "a" * 64


def protected(monkeypatch):
    monkeypatch.setenv("MIDINERO_DESKTOP", "1")
    monkeypatch.setenv("MIDINERO_DESKTOP_TOKEN", TOKEN)
    inner = Starlette(routes=[Route("/{path:path}", lambda _: PlainTextResponse("ok"))])
    return DesktopAuthMiddleware(inner)


@pytest.mark.parametrize(
    "path", ["/health", "/api/accounts", "/", "/assets/app.js", "/docs"]
)
async def test_every_http_path_requires_the_launch_token(monkeypatch, path):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=protected(monkeypatch)),
        base_url="http://test",
    ) as client:
        for headers in ({}, {"X-midinero-Desktop-Token": "wrong"}):
            response = await client.get(path, headers=headers)
            assert response.status_code == 403
            assert response.headers["cache-control"] == "no-store"
            assert TOKEN not in response.text
        assert (
            await client.get(path, headers={"X-midinero-Desktop-Token": TOKEN})
        ).status_code == 200


async def test_disabling_and_reenabling_takes_effect_immediately(monkeypatch):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=protected(monkeypatch)),
        base_url="http://test",
    ) as client:
        assert (await client.get("/health")).status_code == 403
        settings_file.update({"desktop_token_required": False})
        assert (await client.get("/health")).status_code == 200
        settings_file.update({"desktop_token_required": True})
        assert (await client.get("/health")).status_code == 403


async def test_the_token_setting_is_read_from_the_settings_file(monkeypatch):
    """No snapshot, and so no database, can turn localhost protection off (#0425)."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=protected(monkeypatch)),
        base_url="http://test",
    ) as client:
        runtime_settings.install(
            replace(runtime_settings.DEFAULTS, desktop_token_required=False)
        )
        assert (await client.get("/health")).status_code == 403


async def test_duplicate_tokens_are_refused(monkeypatch):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=protected(monkeypatch)),
        base_url="http://test",
    ) as client:
        response = await client.get(
            "/health", headers=[("X-midinero-Desktop-Token", TOKEN)] * 2
        )
        assert response.status_code == 403


def test_desktop_cannot_start_without_a_token(monkeypatch):
    monkeypatch.setenv("MIDINERO_DESKTOP", "1")
    monkeypatch.delenv("MIDINERO_DESKTOP_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="requires a per-launch access token"):
        DesktopAuthMiddleware(Starlette())


async def test_desktop_client_marker_requires_valid_token_even_when_access_is_open(
    monkeypatch,
):
    monkeypatch.setenv("MIDINERO_DESKTOP", "1")
    monkeypatch.setenv("MIDINERO_DESKTOP_TOKEN", TOKEN)
    app = DesktopAuthMiddleware(
        Starlette(
            routes=[
                Route(
                    "/",
                    lambda request: JSONResponse(
                        {"desktop": request.state.desktop_client}
                    ),
                )
            ]
        )
    )
    settings_file.update({"desktop_token_required": False})
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for headers in (
            {},
            {"X-midinero-Desktop-Token": "wrong"},
            {"User-Agent": "Electron/44"},
        ):
            assert (await client.get("/", headers=headers)).json() == {"desktop": False}
        assert (
            await client.get("/", headers={"X-midinero-Desktop-Token": TOKEN})
        ).json() == {"desktop": True}


async def test_web_launches_do_not_require_a_desktop_token(monkeypatch):
    monkeypatch.delenv("MIDINERO_DESKTOP", raising=False)
    app = DesktopAuthMiddleware(
        Starlette(routes=[Route("/health", lambda _: PlainTextResponse("ok"))])
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/health")).status_code == 200


CHALLENGE = "0123456789abcdef" * 4


async def test_readiness_challenge_is_answered_without_the_token(monkeypatch):
    """The probe proves this backend holds the token without being sent it (#0442)."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=protected(monkeypatch)),
        base_url="http://test",
    ) as client:
        response = await client.get(
            "/health", headers={"X-midinero-Desktop-Challenge": CHALLENGE}
        )
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        proof = response.json()["proof"]
        assert proof == readiness_proof(TOKEN.encode(), CHALLENGE.encode())
        assert TOKEN not in response.text
        other = await client.get(
            "/health", headers={"X-midinero-Desktop-Challenge": "f" * 64}
        )
        assert other.json()["proof"] != proof


async def test_readiness_proof_depends_on_the_launch_token(monkeypatch):
    """A proof from one backend is no proof for its replacement."""
    assert readiness_proof(TOKEN.encode(), CHALLENGE.encode()) != readiness_proof(
        ("b" * 64).encode(), CHALLENGE.encode()
    )


@pytest.mark.parametrize(
    ("method", "path", "headers"),
    [
        ("GET", "/api/accounts", [("X-midinero-Desktop-Challenge", CHALLENGE)]),
        ("POST", "/health", [("X-midinero-Desktop-Challenge", CHALLENGE)]),
        ("GET", "/health", [("X-midinero-Desktop-Challenge", "short")]),
        ("GET", "/health", [("X-midinero-Desktop-Challenge", CHALLENGE.upper())]),
        ("GET", "/health", [("X-midinero-Desktop-Challenge", CHALLENGE)] * 2),
    ],
)
async def test_only_a_well_formed_health_challenge_bypasses_the_token(
    monkeypatch, method, path, headers
):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=protected(monkeypatch)),
        base_url="http://test",
    ) as client:
        response = await client.request(method, path, headers=headers)
        assert response.status_code == 403


async def test_web_launches_ignore_the_readiness_challenge(monkeypatch):
    monkeypatch.delenv("MIDINERO_DESKTOP", raising=False)
    app = DesktopAuthMiddleware(
        Starlette(routes=[Route("/health", lambda _: PlainTextResponse("ok"))])
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/health", headers={"X-midinero-Desktop-Challenge": CHALLENGE}
        )
        assert response.text == "ok"
