"""The request-boundary authorization gate (feature #0183, stories #0184/#0185).

Two pieces, both installed once in :mod:`app.main`:

* :class:`IdentityMiddleware` resolves the requester's identity **once** per
  request from the proxy identity headers (see :mod:`app.identity`) and stashes it on
  the request scope, so no route parses a header.
* :func:`enforce_read_only` is an **application-wide dependency**. FastAPI
  attaches it to every path operation on the app — including every router
  included later — and solves it *before* the endpoint's own dependencies, so a
  refusal happens before the database session is opened and before the handler
  body runs.

**Default-deny.** A route is a *protected write* unless its handler carries the
:func:`read_safe` marker. That direction is the whole point: the app's HTTP verbs
do not track its semantics (``POST /api/ledger/search`` is a read, ``POST
/api/chat/sessions/{id}/messages`` starts a conversation turn, ``DELETE
/api/chat/sessions/{id}`` only archives a transcript), so a verb-derived gate
would both refuse legitimate reads and silently admit a future mutating ``GET``.
With default-deny, the failure mode of a forgotten declaration is a visible
refusal, caught by ``tests/test_authz_routes.py`` — never a silent grant.

**What "protected write" means.** A change to *financial records or scheduled
bills/deposits*: ledger entries, accounts and their identifiers, HELOC snapshots,
recurring items, labels, payees, reconciliation, both import flows, and approval of
an agent financial mutation. Operational persistence is **not** a protected write
and stays available to ReadOnly: chat sessions, messages, turns, tool audits,
agent memories, grant *denial*, and the agent-tool settings row.

**The static mount is the one thing the gate does not cover, deliberately.**
The application-wide dependency reaches every *path operation*, which is every
route any router registers — but a Starlette ``Mount`` is not one, so the built
frontend served by :mod:`app.spa` (#0212) is outside it. That is the behaviour
wanted rather than a hole: a ReadOnly viewer must be able to load the
application, and the bundle is inert — it carries no data, grants nothing, and
every request the loaded app then makes is an ordinary API request that this gate
does cover. It is also the only exemption: ``tests/test_spa.py`` asserts the
mount answers nothing under a reserved API prefix, and
``tests/test_authz_routes.py`` still records a classification for every routed
path.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from fastapi import HTTPException, Request, status
from fastapi.routing import iter_route_contexts
from starlette.datastructures import Headers
from starlette.routing import BaseRoute
from starlette.types import ASGIApp, Receive, Scope, Send

from app.identity import (
    DEFAULT_ANONYMOUS_ROLE,
    DISPLAY_NAME_HEADER,
    LOGIN_HEADER,
    RequestIdentity,
    Role,
    resolve_identity,
)

#: Attribute stamped on a route handler by :func:`read_safe`.
READ_SAFE_ATTR = "__midinero_read_safe__"

#: Key under which the resolved identity is stored on the request scope state.
IDENTITY_STATE_KEY = "identity"

#: Refusal body. It names the restriction and discloses nothing about the
#: requester, the headers, or the configured role map.
READ_ONLY_REFUSAL = (
    "This session is read-only. Changes to financial records and scheduled "
    "bills or deposits are not permitted."
)

#: FastAPI's own documentation routes. They are plain Starlette routes, carry no
#: dependencies, and are therefore never gated; the inventory test records them
#: as read-safe explicitly rather than inferring it.
FRAMEWORK_READ_SAFE_PATHS = frozenset(
    {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
)


def read_safe[F: Callable[..., Any]](endpoint: F) -> F:
    """Declare a route handler safe for a ``ReadOnly`` requester.

    Apply it *below* the router decorator so the marker lands on the function the
    route registers::

        @router.get("")
        @read_safe
        async def list_accounts(...): ...

    Use it for reads, and for writes that touch only operational state (chat
    bookkeeping, agent settings). Never for a change to a financial record or a
    scheduled bill/deposit — leaving a route unmarked is what protects it.
    """
    setattr(endpoint, READ_SAFE_ATTR, True)
    return endpoint


def is_read_safe(endpoint: object) -> bool:
    """Return whether ``endpoint`` was declared read-safe."""
    return bool(getattr(endpoint, READ_SAFE_ATTR, False))


def identity_from_headers(
    headers: Headers,
    *,
    role_map: Mapping[str, Role],
    default_role: Role,
    anonymous_role: Role = DEFAULT_ANONYMOUS_ROLE,
) -> RequestIdentity:
    """Resolve the identity a proxy asserted for one request's headers."""
    return resolve_identity(
        headers.get(LOGIN_HEADER),
        headers.get(DISPLAY_NAME_HEADER),
        role_map=role_map,
        default_role=default_role,
        anonymous_role=anonymous_role,
    )


def _identity_settings(settings_: Any) -> dict[str, Any]:
    """The three configured identity inputs, named once for both call sites."""
    return {
        "role_map": settings_.identity_role_map,
        "default_role": settings_.identity_unmapped_role,
        "anonymous_role": settings_.identity_unasserted_role,
    }


class IdentityMiddleware:
    """Resolve the requester's identity once and put it on the request scope.

    Written as pure ASGI rather than ``BaseHTTPMiddleware`` so it never wraps the
    response body — the chat SSE stream stays exactly what the route returns.
    ``settings_provider`` is called per request, so a test that patches the
    configured role map takes effect without rebuilding the application.
    """

    def __init__(self, app: ASGIApp, *, settings_provider: Callable[[], Any]) -> None:
        self.app = app
        self._settings = settings_provider

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            settings_ = self._settings()
            scope.setdefault("state", {})[IDENTITY_STATE_KEY] = identity_from_headers(
                Headers(scope=scope), **_identity_settings(settings_)
            )
        await self.app(scope, receive, send)


def request_identity(request: Request) -> RequestIdentity:
    """FastAPI dependency exposing the identity resolved at the boundary.

    Falls back to resolving from the request's own headers when the middleware
    did not run (a router mounted onto a bare test application), so the answer is
    the same either way.
    """
    resolved = request.scope.get("state", {}).get(IDENTITY_STATE_KEY)
    if isinstance(resolved, RequestIdentity):
        return resolved
    from app.config import settings

    return identity_from_headers(request.headers, **_identity_settings(settings))


async def enforce_read_only(request: Request) -> None:
    """Refuse a protected write for a ``ReadOnly`` requester.

    Installed as an application-wide dependency, so it applies to every route the
    app has or will have, and runs before the route's own dependencies — nothing
    is read from or written to the database on a refused request.
    """
    identity = request_identity(request)
    if identity.can_write:
        return
    if is_read_safe(request.scope.get("endpoint")):
        return
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=READ_ONLY_REFUSAL)


def route_classifications(
    routes: Iterable[BaseRoute],
) -> dict[tuple[str, str], bool]:
    """Return ``{(method, path): read_safe}`` for every routed method.

    The route-inventory test (``tests/test_authz_routes.py``) compares this to a
    recorded expectation, so a new route cannot land without someone declaring
    what a ReadOnly requester may do with it.
    """
    inventory: dict[tuple[str, str], bool] = {}
    for context in iter_route_contexts(list(routes)):
        path = context.path
        if path is None:
            continue
        classification = path in FRAMEWORK_READ_SAFE_PATHS or is_read_safe(
            context.endpoint
        )
        for method in sorted(context.methods or set()):
            if method == "HEAD":
                continue
            inventory[(method, path)] = classification
    return inventory
