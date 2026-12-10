"""Serving the built frontend from the API process (story #0212).

The interesting cases are the two that separate "works" from "correct": a deep
link must return the shell rather than a 404, and an unknown path under an API
prefix must keep the API's 404 rather than being handed a page of HTML for a
client to parse as JSON.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from starlette.responses import StreamingResponse

from app import spa
from app.authz import IdentityMiddleware, enforce_read_only, read_safe
from app.identity import LOGIN_HEADER, Role
from app.main import app as real_app
from app.spa import SinglePageApp

_SHELL = "<!doctype html><title>midinero</title>"
_BUNDLE = "console.log('bundle')"

READ_ONLY = {LOGIN_HEADER: "guest@example.com"}


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    """A directory shaped like ``frontend/dist`` after ``pnpm build``."""
    (tmp_path / "index.html").write_text(_SHELL, encoding="utf-8")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "index-a1b2c3d4.js").write_text(_BUNDLE, encoding="utf-8")
    (tmp_path / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    return tmp_path


@pytest.fixture
def client(dist: Path) -> Iterator[httpx.AsyncClient]:
    """A minimal app shaped like the real one: routers first, mount last."""
    from fastapi import Depends

    app = FastAPI(dependencies=[Depends(enforce_read_only)])
    app.add_middleware(
        IdentityMiddleware,
        settings_provider=lambda: _IdentitySettings(),
    )

    @app.get("/api/accounts")
    @read_safe
    async def accounts() -> list[dict[str, str]]:
        return [{"name": "Checking"}]

    @app.post("/api/accounts")
    async def create_account() -> dict[str, str]:  # deliberately not read-safe
        return {"name": "Checking"}

    @app.get("/api/stream")
    @read_safe
    async def stream() -> StreamingResponse:
        async def frames():
            for index in range(3):
                yield f"data: {index}\n\n".encode()
                await asyncio.sleep(0)

        return StreamingResponse(frames(), media_type="text/event-stream")

    app.mount("/", SinglePageApp(directory=str(dist)), name="frontend")
    transport = httpx.ASGITransport(app=app)
    yield httpx.AsyncClient(transport=transport, base_url="http://test")


class _IdentitySettings:
    """The three identity inputs, with every login mapped to ReadOnly."""

    identity_role_map = {"guest@example.com": Role.READ_ONLY}
    identity_unmapped_role = Role.READ_ONLY
    identity_unasserted_role = Role.ADMIN


# ---- the SPA fallback ------------------------------------------------------


async def test_the_root_serves_the_shell(client: httpx.AsyncClient) -> None:
    response = await client.get("/")
    assert response.status_code == 200
    assert response.text == _SHELL


@pytest.mark.parametrize(
    "path",
    ["/accounts", "/budget", "/chat/7", "/accounts/12/ledger"],
)
async def test_a_client_route_returns_the_shell_with_a_200(
    client: httpx.AsyncClient, path: str
) -> None:
    """`createWebHistory()` means a reload or a deep link is a real request."""
    response = await client.get(path)
    assert response.status_code == 200
    assert response.text == _SHELL


async def test_an_asset_is_served_as_itself_not_as_the_shell(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/assets/index-a1b2c3d4.js")
    assert response.status_code == 200
    assert response.text == _BUNDLE


@pytest.mark.parametrize("path", ["/", "/chat/7", "/assets/index-a1b2c3d4.js"])
async def test_the_shell_cannot_load_a_remote_resource(
    client: httpx.AsyncClient, path: str
) -> None:
    """Injected markup in the app's document fetches nothing off-origin (#0443)."""
    response = await client.get(path)
    policy = {
        name: values
        for name, *values in (
            directive.split()
            for directive in response.headers["content-security-policy"].split(";")
        )
    }
    assert policy["default-src"] == ["'self'"]
    assert policy["script-src"] == ["'self'"]
    for directive in ("img-src", "font-src", "connect-src", "frame-src", "style-src"):
        assert all(
            source in {"'self'", "'unsafe-inline'", "data:", "blob:"}
            for source in policy[directive]
        ), directive
    assert policy["object-src"] == ["'none'"]
    assert policy["base-uri"] == ["'none'"]
    assert policy["form-action"] == ["'none'"]
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-dns-prefetch-control"] == "off"
    assert response.headers["x-content-type-options"] == "nosniff"


# ---- what the shell must never answer for ----------------------------------


async def test_an_unknown_api_path_keeps_the_api_404(
    client: httpx.AsyncClient,
) -> None:
    """A client bug must not surface as HTML parsed as JSON."""
    response = await client.get("/api/nope")
    assert response.status_code == 404
    assert "text/html" not in response.headers["content-type"]
    assert _SHELL not in response.text


async def test_a_registered_api_route_is_not_shadowed_by_the_mount(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/api/accounts")
    assert response.status_code == 200
    assert response.json() == [{"name": "Checking"}]


@pytest.mark.parametrize(
    "path", ["/health", "/api", "/test-support/anything", "/openapi.json", "/docs"]
)
def test_every_reserved_prefix_is_recognized(path: str) -> None:
    assert spa.is_reserved(path)


@pytest.mark.parametrize("path", ["/", "/accounts", "/apiary", "/healthy"])
def test_a_client_route_is_not_mistaken_for_a_reserved_one(path: str) -> None:
    assert not spa.is_reserved(path)


def test_every_routed_path_lives_under_a_reserved_prefix() -> None:
    """The mount is registered last, so anything it could shadow is a bug.

    Pinned here rather than left to review: a new router mounted outside these
    prefixes would start returning the SPA shell for its own 404s, and nothing
    else in the suite would notice.
    """
    unreserved = sorted(
        route.path
        for route in real_app.routes
        if getattr(route, "path", None) and not spa.is_reserved(route.path)
    )
    assert unreserved == []


# ---- caching ---------------------------------------------------------------


async def test_a_hashed_asset_is_immutable_and_the_shell_revalidates(
    client: httpx.AsyncClient,
) -> None:
    """A deploy is picked up on the next load, not after a manual cache clear."""
    asset = await client.get("/assets/index-a1b2c3d4.js")
    assert asset.headers["cache-control"] == spa.IMMUTABLE
    for path in ("/", "/accounts", "/favicon.svg"):
        response = await client.get(path)
        assert response.headers["cache-control"] == spa.REVALIDATE, path


# ---- the read-only gate ----------------------------------------------------


async def test_a_read_only_viewer_can_load_the_application(
    client: httpx.AsyncClient,
) -> None:
    """The mount is outside ``enforce_read_only`` on purpose (see app/spa.py)."""
    for path in ("/", "/accounts", "/assets/index-a1b2c3d4.js"):
        response = await client.get(path, headers=READ_ONLY)
        assert response.status_code == 200, path
    # …and the gate still covers everything the loaded app then calls.
    refused = await client.post("/api/accounts", headers=READ_ONLY)
    assert refused.status_code == 403


# ---- what the mount must not disturb ---------------------------------------


async def test_a_stream_still_arrives_frame_by_frame_with_the_mount_installed(
    client: httpx.AsyncClient,
) -> None:
    """The chat SSE stream is what the route returns; the mount is beside it.

    Serving the bundle from uvicorn is what removes the buffering question
    entirely — there is no proxy inside the deployment to tell not to buffer.
    What is checked here is that installing the mount left the stream a stream:
    the SSE media type survives and no ``content-length`` appears, which is what
    a response the app had to buffer in order to measure would produce.
    """
    body = ""
    async with client.stream("GET", "/api/stream") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert "content-length" not in response.headers
        async for chunk in response.aiter_text():
            body += chunk
    assert body == "data: 0\n\ndata: 1\n\ndata: 2\n\n"


async def test_runtime_files_have_opaque_origin_headers_and_no_spa_fallback(
    client, dist
):
    runtime = dist / "report-runtime"
    runtime.mkdir()
    (runtime / "bridge.js").write_text("window.mn = {}")
    response = await client.get("/report-runtime/bridge.js")
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "*"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-cache"
    assert "javascript" in response.headers["content-type"]
    assert (await client.get("/report-runtime/unknown.js")).status_code == 404
