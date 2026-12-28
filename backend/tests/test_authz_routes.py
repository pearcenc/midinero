"""The route inventory and the default-deny gate (story #0185).

``EXPECTED`` below is the recorded effective classification of **every** routed
method in the application. Adding a route without recording it here fails
``test_route_inventory_matches_the_recorded_classification`` — which is the
point: a new route is a protected write until somebody reviews it and says
otherwise, and the review is visible in this file's diff.

``True`` = read-safe (a ReadOnly requester may call it).
``False`` = protected write (refused with 403 for ReadOnly).
"""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from pydantic import ValidationError
from starlette.routing import BaseRoute

import app.config as config_module
from app.authz import (
    READ_ONLY_REFUSAL,
    IdentityMiddleware,
    enforce_read_only,
    is_read_safe,
    read_safe,
    request_identity,
    route_classifications,
)
from app.identity import ANONYMOUS_IDENTITY, RequestIdentity, Role
from app.main import app as fastapi_app

# (method, path) -> read-safe?
EXPECTED: dict[tuple[str, str], bool] = {
    ("GET", "/api/chat/sessions/{session_id}/report/revisions/{revision}"): True,
    ("GET", "/api/chat/sessions/{session_id}/report"): True,
    ("GET", "/api/chat/sessions/{session_id}/report/revisions/{revision}/source"): True,
    (
        "POST",
        "/api/chat/sessions/{session_id}/report/revisions/{revision}/render",
    ): True,
    ("GET", "/api/chat/sessions/{session_id}/report/revisions/{revision}/frame"): True,
    ("GET", "/api/budget"): True,
    # --- accounts ---------------------------------------------------------
    ("GET", "/api/accounts"): True,
    ("POST", "/api/accounts"): False,
    ("GET", "/api/accounts/{account_id}"): True,
    ("PATCH", "/api/accounts/{account_id}"): False,
    ("DELETE", "/api/accounts/{account_id}"): False,
    ("GET", "/api/accounts/{account_id}/heloc"): True,
    ("GET", "/api/accounts/{account_id}/heloc/snapshots"): True,
    ("POST", "/api/accounts/{account_id}/heloc/snapshots"): False,
    ("GET", "/api/accounts/{account_id}/identifiers"): True,
    ("POST", "/api/accounts/{account_id}/identifiers"): False,
    # --- ledger -----------------------------------------------------------
    ("GET", "/api/accounts/{account_id}/ledger"): True,
    ("POST", "/api/accounts/{account_id}/ledger"): False,
    ("PATCH", "/api/accounts/{account_id}/ledger/{entry_id}"): False,
    ("DELETE", "/api/accounts/{account_id}/ledger/{entry_id}"): False,
    ("POST", "/api/accounts/{account_id}/ledger/{entry_id}/reconcile/accept"): False,
    ("POST", "/api/accounts/{account_id}/ledger/{entry_id}/reconcile/reject"): False,
    ("POST", "/api/accounts/{account_id}/ledger/{entry_id}/reconcile/unmatch"): False,
    ("POST", "/api/accounts/{account_id}/ledger/{entry_id}/reconcile/match"): False,
    (
        "POST",
        "/api/accounts/{account_id}/ledger/{entry_id}/reconcile/manual-accept",
    ): False,
    (
        "POST",
        "/api/accounts/{account_id}/ledger/{entry_id}/reconcile/manual-unmatch",
    ): False,
    # --- ledger search ----------------------------------------------------
    ("GET", "/api/ledger/search"): True,
    # A POST that only resolves a selection to entry ids — a read.
    ("POST", "/api/ledger/search/label-selection"): True,
    ("POST", "/api/ledger/search/bulk-label"): False,
    # --- chat: operational persistence is read-safe ------------------------
    ("GET", "/api/chat/sessions"): True,
    ("POST", "/api/chat/sessions"): True,
    ("PATCH", "/api/chat/sessions/{session_id}"): True,
    ("DELETE", "/api/chat/sessions/{session_id}"): True,
    ("GET", "/api/chat/sessions/{session_id}/tool-policies"): False,
    ("PUT", "/api/chat/sessions/{session_id}/tool-policies"): False,
    ("GET", "/api/chat/sessions/{session_id}/messages"): True,
    ("POST", "/api/chat/sessions/{session_id}/messages"): True,
    ("GET", "/api/chat/sessions/{session_id}/turns"): True,
    # Uploads change no financial data (#0413).
    ("POST", "/api/chat/sessions/{session_id}/uploads"): True,
    ("GET", "/api/chat/sessions/{session_id}/uploads"): True,
    ("DELETE", "/api/chat/sessions/{session_id}/uploads/{upload_id}"): True,
    ("POST", "/api/chat/sessions/{session_id}/turns/{turn_id}/cancel"): True,
    # Approving an agent financial mutation is the one protected write here;
    # denial can only prevent a change, so it stays available.
    ("POST", "/api/chat/grants/{grant_id}/approved"): False,
    ("POST", "/api/chat/grants/{grant_id}/denied"): True,
    # --- forecast / identity / settings ------------------------------------
    ("GET", "/api/forecast"): True,
    ("GET", "/api/identity"): True,
    ("GET", "/api/backups"): True,
    ("GET", "/api/live-updates"): True,
    ("GET", "/api/settings/agent-tools"): True,
    # Agent-tool settings are operational state, not a financial record.
    ("PATCH", "/api/settings/agent-tools"): True,
    # The runtime-editable settings row follows the same rule (#0198): it is
    # operational state, so the endpoints are read-safe. The one setting that
    # changes reported financial numbers — `local_timezone` — is gated *inside*
    # the handler on `can_write` rather than by taking the whole endpoint away,
    # because a ReadOnly viewer may still turn the model routes and the budgets.
    ("GET", "/api/settings/application"): True,
    ("GET", "/api/settings/mcp"): True,
    ("POST", "/api/settings/mcp/token"): False,
    ("GET", "/api/settings/help"): True,
    ("POST", "/api/settings/help/{topic}/dismiss"): True,
    # Presentation only: a layout changes what is drawn, never a record (#0437).
    ("GET", "/api/settings/grid-layouts"): True,
    ("PUT", "/api/settings/grid-layouts/{grid_id}"): True,
    ("DELETE", "/api/settings/grid-layouts/{grid_id}"): True,
    ("PATCH", "/api/settings/application"): True,
    # Read-only diagnostics and the read-only memory list: no write at all, and
    # no secret served, so both are read-safe for every role (#0202/#0203).
    ("GET", "/api/settings/system"): True,
    # The model list for the Settings selects: ids and labels, no secret (#0330).
    ("GET", "/api/settings/models"): True,
    ("GET", "/api/settings/playbooks"): True,
    ("GET", "/api/settings/playbooks/references"): False,
    ("GET", "/api/settings/playbooks/{playbook_id}/revisions"): True,
    ("POST", "/api/settings/playbooks"): False,
    ("PUT", "/api/settings/playbooks/{playbook_id}"): False,
    ("DELETE", "/api/settings/playbooks/{playbook_id}"): False,
    ("GET", "/api/chat/sessions/{chat_id}/playbook-drafts"): False,
    ("POST", "/api/chat/sessions/{chat_id}/playbook-drafts"): False,
    ("PUT", "/api/chat/sessions/{chat_id}/playbook-drafts/{draft_id}/review"): False,
    ("POST", "/api/chat/sessions/{chat_id}/playbook-drafts/{draft_id}/accept"): False,
    ("DELETE", "/api/chat/sessions/{chat_id}/playbook-drafts/{draft_id}"): False,
    ("POST", "/api/chat/sessions/{chat_id}/turns/{turn_id}/verify-playbook"): False,
    ("GET", "/api/settings/memories"): True,
    # Device codes, account state and endpoint metadata are Admin-only.
    ("GET", "/api/settings/codex/status"): False,
    ("POST", "/api/settings/codex/login"): False,
    ("DELETE", "/api/settings/codex/login"): False,
    ("GET", "/api/settings/chat-mcp"): False,
    ("POST", "/api/settings/chat-mcp"): False,
    ("POST", "/api/settings/chat-mcp/discover"): False,
    ("PUT", "/api/settings/chat-mcp/{service_id}"): False,
    ("DELETE", "/api/settings/chat-mcp/{service_id}"): False,
    ("GET", "/api/settings/providers"): False,
    ("POST", "/api/settings/providers"): False,
    ("PUT", "/api/settings/providers/{endpoint_id}"): False,
    ("DELETE", "/api/settings/providers/{endpoint_id}"): False,
    ("PUT", "/api/settings/providers/{endpoint_id}/token"): False,
    ("DELETE", "/api/settings/providers/{endpoint_id}/token"): False,
    ("PUT", "/api/settings/provider-selection"): False,
    # --- imports ----------------------------------------------------------
    ("POST", "/api/import"): False,
    ("POST", "/api/import/parse"): False,
    ("GET", "/api/import-money/status"): True,
    ("POST", "/api/import-money/commit"): False,
    ("POST", "/api/import-money/parse"): False,
    # --- payees / recurring / labels ----------------------------------------
    ("GET", "/api/payees"): True,
    ("POST", "/api/payees"): False,
    ("GET", "/api/recurring"): True,
    ("POST", "/api/recurring"): False,
    ("GET", "/api/recurring/frequencies"): True,
    ("GET", "/api/recurring/{item_id}"): True,
    ("PATCH", "/api/recurring/{item_id}"): False,
    ("DELETE", "/api/recurring/{item_id}"): False,
    ("POST", "/api/recurring/{item_id}/enter"): False,
    ("POST", "/api/recurring/{item_id}/skip"): False,
    ("GET", "/api/recurring/{item_id}/occurrences"): True,
    ("PUT", "/api/recurring/{item_id}/occurrences"): False,
    ("GET", "/api/recurring/{item_id}/override-impact"): True,
    ("GET", "/api/labels"): True,
    ("POST", "/api/labels"): False,
    ("PATCH", "/api/labels/{label_id}"): False,
    ("DELETE", "/api/labels/{label_id}"): False,
    ("PUT", "/api/labels/spending-visibility"): False,
    # --- framework --------------------------------------------------------
    ("GET", "/health"): True,
    ("GET", "/openapi.json"): True,
    ("GET", "/docs"): True,
    ("GET", "/docs/oauth2-redirect"): True,
    ("GET", "/redoc"): True,
}


def test_route_inventory_matches_the_recorded_classification() -> None:
    """Every routed method is classified, and matches what was reviewed here.

    A failure means a route was added, removed, or reclassified. Record the new
    route above — as ``False`` unless it is genuinely safe for a ReadOnly
    requester — and mark its handler with ``@read_safe`` if it is.
    """
    actual = route_classifications(fastapi_app.routes)
    assert actual == EXPECTED


def test_pathless_routes_are_skipped_by_the_inventory() -> None:
    """A routeless entry (a bare ``BaseRoute``) contributes nothing to classify."""

    class _Pathless(BaseRoute):
        pass

    assert route_classifications([_Pathless()]) == {}


async def test_the_middleware_ignores_non_http_scopes() -> None:
    """Lifespan and websocket scopes carry no headers to resolve."""
    seen: list[str] = []

    async def _downstream(scope, _receive, _send) -> None:
        seen.append(scope["type"])

    middleware = IdentityMiddleware(
        _downstream, settings_provider=lambda: config_module.settings
    )
    scope: dict[str, object] = {"type": "lifespan"}
    await middleware(scope, None, None)  # type: ignore[arg-type]
    assert seen == ["lifespan"]
    assert "state" not in scope


def test_most_routes_are_protected_by_default() -> None:
    """Sanity floor: default-deny is doing real work, not classifying nothing."""
    protected = [key for key, safe in EXPECTED.items() if not safe]
    assert len(protected) >= 30


# --- the gate itself --------------------------------------------------------


class _Scope:
    """Minimal stand-in for a request with a resolved identity on its scope."""

    def __init__(self, identity: RequestIdentity, endpoint: object) -> None:
        self.scope = {"state": {"identity": identity}, "endpoint": endpoint}
        self.headers: dict[str, str] = {}


def _marked() -> object:
    @read_safe
    def handler() -> None: ...

    return handler


def _unmarked() -> object:
    def handler() -> None: ...

    return handler


def test_read_safe_marks_only_the_declared_handler() -> None:
    assert is_read_safe(_marked()) is True
    assert is_read_safe(_unmarked()) is False
    assert is_read_safe(None) is False


async def test_admin_passes_every_route_including_undeclared_ones() -> None:
    await enforce_read_only(_Scope(ANONYMOUS_IDENTITY, _unmarked()))  # type: ignore[arg-type]


async def test_read_only_passes_a_declared_read_safe_route() -> None:
    identity = RequestIdentity("Guest", Role.READ_ONLY, True)
    await enforce_read_only(_Scope(identity, _marked()))  # type: ignore[arg-type]


async def test_read_only_is_refused_on_an_undeclared_route() -> None:
    identity = RequestIdentity("Guest", Role.READ_ONLY, True)
    with pytest.raises(HTTPException) as excinfo:
        await enforce_read_only(_Scope(identity, _unmarked()))  # type: ignore[arg-type]
    assert excinfo.value.status_code == 403
    assert excinfo.value.detail == READ_ONLY_REFUSAL


def test_the_refusal_discloses_nothing_about_the_requester() -> None:
    lowered = READ_ONLY_REFUSAL.lower()
    for leak in ("@", "login", "header", "x-tailscale", "admin", "map"):
        assert leak not in lowered


# --- the request-boundary seam ---------------------------------------------


async def test_identity_resolves_once_and_reaches_a_route_without_header_parsing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A route asks for the identity; the middleware already resolved it."""
    monkeypatch.setattr(
        config_module.settings, "identity_roles", "boss@example.com=Admin"
    )
    transport = httpx.ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        anon = await client.get("/api/identity")
        assert anon.json() == {
            "display_name": "Anon Admin",
            "role": "Admin",
            "asserted": False,
        }
        boss = await client.get(
            "/api/identity",
            headers={
                "X-Tailscale-User-LoginName": "BOSS@example.com",
                "X-Tailscale-User-DisplayName": "The Boss",
            },
        )
        assert boss.json() == {
            "display_name": "The Boss",
            "role": "Admin",
            "asserted": True,
        }
        guest = await client.get(
            "/api/identity",
            headers={"X-Tailscale-User-LoginName": "guest@example.com"},
        )
        assert guest.json() == {
            "display_name": "guest@example.com",
            "role": "ReadOnly",
            "asserted": True,
        }


async def test_identity_response_never_echoes_the_login_or_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config_module.settings, "identity_roles", "")
    transport = httpx.ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        resp = await client.get(
            "/api/identity",
            headers={
                "X-Tailscale-User-LoginName": "secret@example.com",
                "X-Tailscale-User-DisplayName": "Shown Name",
            },
        )
    body = resp.json()
    assert set(body) == {"display_name", "role", "asserted"}
    assert "secret@example.com" not in resp.text


async def test_read_only_write_is_refused_before_the_handler_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No database session is opened for a refused request.

    ``get_session`` is replaced with a tripwire: reaching it at all would mean
    the gate ran too late.
    """
    import app.db as db_module

    def _tripwire() -> None:
        raise AssertionError("the database session was opened for a refused request")

    monkeypatch.setattr(config_module.settings, "identity_roles", "")
    monkeypatch.setattr(db_module, "SessionFactory", _tripwire)
    transport = httpx.ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        resp = await client.post(
            "/api/accounts",
            json={"name": "Nope", "kind": "checking"},
            headers={"X-Tailscale-User-LoginName": "guest@example.com"},
        )
    assert resp.status_code == 403
    assert resp.json() == {"detail": READ_ONLY_REFUSAL}


# --- the configured anonymous role (story #0193) -----------------------------


def test_the_anonymous_role_setting_defaults_to_admin_and_parses_leniently() -> None:
    """An unconfigured deployment keeps today's fail-open behaviour."""
    assert config_module.Settings(_env_file=None).identity_unasserted_role is Role.ADMIN
    configured = config_module.Settings(
        _env_file=None, identity_anonymous_role="read-only"
    )
    assert configured.identity_unasserted_role is Role.READ_ONLY


def test_an_unknown_anonymous_role_fails_at_boot_not_at_a_request() -> None:
    with pytest.raises(ValidationError):
        config_module.Settings(_env_file=None, identity_anonymous_role="Owner")


async def test_a_readonly_anonymous_role_makes_an_unproxied_request_read_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The setting reaches the same gate an identified ReadOnly login hits."""
    monkeypatch.setattr(config_module.settings, "identity_roles", "")
    monkeypatch.setattr(
        config_module.settings, "identity_anonymous_role", Role.READ_ONLY.value
    )
    transport = httpx.ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        # No login header at all — the case that is Admin by default.
        who = await client.get("/api/identity")
        assert who.json() == {
            "display_name": "Anon ReadOnly",
            "role": "ReadOnly",
            "asserted": False,
        }
        refused = await client.post(
            "/api/accounts", json={"name": "Nope", "kind": "checking"}
        )
    assert refused.status_code == 403
    assert refused.json() == {"detail": READ_ONLY_REFUSAL}


async def test_the_anonymous_role_leaves_identified_logins_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        config_module.settings, "identity_roles", "boss@example.com=Admin"
    )
    monkeypatch.setattr(
        config_module.settings, "identity_anonymous_role", Role.READ_ONLY.value
    )
    transport = httpx.ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        boss = await client.get(
            "/api/identity",
            headers={"X-Tailscale-User-LoginName": "boss@example.com"},
        )
    assert boss.json()["role"] == "Admin"
    assert boss.json()["asserted"] is True


async def test_request_identity_falls_back_when_the_middleware_did_not_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A route mounted on a bare app still resolves the same identity.

    The middleware is the boundary in production; the dependency's header
    fallback is what keeps a router-level unit test honest instead of silently
    anonymous.
    """
    monkeypatch.setattr(
        config_module.settings, "identity_roles", "boss@example.com=Admin"
    )
    bare = FastAPI()

    @bare.get("/who")
    async def who(request: Request) -> dict[str, object]:
        identity = request_identity(request)
        return {"role": identity.role.value, "name": identity.display_name}

    transport = httpx.ASGITransport(app=bare)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        resp = await client.get(
            "/who", headers={"X-Tailscale-User-LoginName": "boss@example.com"}
        )
    assert resp.json() == {"role": "Admin", "name": "boss@example.com"}
