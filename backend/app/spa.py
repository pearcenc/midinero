"""Serve the built frontend from the same process that serves the API (#0212).

`pnpm build` emits `frontend/dist`; until this story nothing read it, so the
request path in "prod" was the Vite **development** server behind a hand-run
proxy. Mounting the bundle here makes a deployment one process on one port with
no reverse proxy inside it — which also settles the chat SSE stream, because the
stream is simply what the route returns rather than something a proxy has to be
told not to buffer.

Three details decide whether this is correct rather than merely working:

* **The router uses ``createWebHistory()``.** A reload or a bookmarked deep link
  on ``/accounts`` arrives as a real request for a path that is not a file, and
  must get the SPA shell. Starlette's ``StaticFiles(html=True)`` does *not* do
  this — its ``html`` flag covers directory indexes and a ``404.html``, not
  unmatched paths served as the shell with a 200.
* **The shell must never answer for the API.** The mount is registered last and
  matches everything left over, so an unknown path under a reserved prefix would
  otherwise come back as a page of HTML for a client to parse as JSON. Those
  prefixes keep the API's own 404 here, and ``tests/test_spa.py`` pins that every
  routed API path starts with one of them — so a new router cannot quietly
  become shadowed.
* **Caching follows the filename.** Vite hashes everything under ``assets/``, so
  those are immutable for a year; the shell is revalidated on every load, which
  is what makes a deploy visible on the next page load rather than after a
  manual cache clear.

The mount is **not** covered by the application-wide ``enforce_read_only``
dependency, because a Starlette ``Mount`` is not a path operation. That is the
behaviour this wants: a ReadOnly viewer must be able to load the application, and
the bundle is inert — it carries no data and grants nothing. Every request the
loaded app then makes is an ordinary API request and is gated normally. See
:mod:`app.authz`.
"""

from __future__ import annotations

import os
from typing import Final

from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

#: Every top-level path the server owns. A request under one of these is the
#: API's to answer — including with its own 404 — and is never given the SPA
#: shell. ``tests/test_spa.py`` asserts every routed path starts with one.
RESERVED_PREFIXES: Final = (
    "/api",
    "/report-runtime",
    "/health",
    "/mcp",
    "/test-support",
    "/openapi.json",
    "/docs",
    "/redoc",
)

#: The built shell, relative to the mounted directory.
INDEX: Final = "index.html"

#: Vite writes every hashed file here; the name changes whenever the bytes do.
HASHED_DIR: Final = "assets/"

#: The application's own document may load only its bundle and its own API, so
#: injected markup cannot fetch a remote resource (#0443). Styles stay inline-
#: capable for ECharts and Vue style bindings; nothing inline may run.
APP_CSP: Final = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "media-src 'none'",
        "object-src 'none'",
        "frame-src 'self'",
        "worker-src 'self'",
        "manifest-src 'self'",
        "form-action 'none'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
    ]
)

#: Sent with every file the mount serves; only a document acts on the CSP.
SECURITY_HEADERS: Final = {
    "content-security-policy": APP_CSP,
    "referrer-policy": "no-referrer",
    "x-content-type-options": "nosniff",
    "x-dns-prefetch-control": "off",
}

IMMUTABLE: Final = "public, max-age=31536000, immutable"
REVALIDATE: Final = "no-cache"


def is_reserved(path: str) -> bool:
    """Whether ``path`` belongs to the API rather than to the client router."""
    return any(
        path == prefix or path.startswith(f"{prefix}/") for prefix in RESERVED_PREFIXES
    )


class SinglePageApp(StaticFiles):
    """The built bundle, with an SPA fallback and filename-shaped caching."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        # StaticFiles supplies an OS-normalized path even for HTTP route checks.
        route_path = path.replace(os.sep, "/")
        try:
            response = await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404 or is_reserved(f"/{route_path}"):
                raise
            # A client route, a reload, or a bookmarked deep link. The shell is
            # the right answer and 200 is the right status for it: the route
            # exists, it is simply resolved in the browser.
            response = await super().get_response(INDEX, scope)
            route_path = INDEX
        if response.status_code < 400:
            response.headers["cache-control"] = (
                IMMUTABLE if route_path.startswith(HASHED_DIR) else REVALIDATE
            )
        response.headers.update(SECURITY_HEADERS)
        if route_path.startswith("report-runtime/"):
            response.headers["access-control-allow-origin"] = "*"
        return response
