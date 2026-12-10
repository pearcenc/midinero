"""DB-enabled tests for the authorization gate (stories #0185/#0186).

Runs against ``MIDINERO_DATABASE_URL`` (the test DB) like the other integration
suites. Covers the same endpoint refused for ReadOnly and succeeding for Admin,
that a refused request leaves no row behind, and that a pending agent grant can
be denied but not approved by a ReadOnly requester.
"""

from __future__ import annotations

import os

import httpx
import pytest
from sqlalchemy import select, text

import app.config as config_module
from app.authz import READ_ONLY_REFUSAL
from app.db import SessionFactory
from app.main import app
from app.models import Account, ChatSession, ChatTurn, ChatTurnStatus

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("MIDINERO_DATABASE_URL"),
        reason="MIDINERO_DATABASE_URL not set",
    ),
]

READ_ONLY = {"X-Tailscale-User-LoginName": "guest@example.com"}
ADMIN = {"X-Tailscale-User-LoginName": "boss@example.com"}


@pytest.fixture(autouse=True)
async def _clean_db() -> None:
    from app.db import engine

    async with SessionFactory() as session:
        for table in (
            "chat_tool_calls",
            "chat_messages",
            "chat_turns",
            "chat_sessions",
            "ledger_entries",
            "account_identifiers",
            "accounts",
        ):
            await session.execute(text(f"DELETE FROM {table}"))
        await session.commit()
    await engine.dispose()
    yield
    await engine.dispose()


@pytest.fixture(autouse=True)
def _role_map(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        config_module.settings, "identity_roles", "boss@example.com=Admin"
    )


@pytest.fixture
async def client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _accounts() -> list[Account]:
    async with SessionFactory() as session:
        return list((await session.execute(select(Account))).scalars().all())


async def test_same_endpoint_refuses_read_only_and_accepts_admin(client) -> None:
    body = {"name": "Shared Checking", "kind": "checking"}

    refused = await client.post("/api/accounts", json=body, headers=READ_ONLY)
    assert refused.status_code == 403
    assert refused.json() == {"detail": READ_ONLY_REFUSAL}
    # The refusal happened before the handler: nothing was written.
    assert await _accounts() == []

    allowed = await client.post("/api/accounts", json=body, headers=ADMIN)
    assert allowed.status_code == 201, allowed.text
    assert [account.name for account in await _accounts()] == ["Shared Checking"]


async def test_anonymous_requests_keep_full_admin_capability(client) -> None:
    """The existing local dev, pytest, and e2e flows are unchanged."""
    created = await client.post(
        "/api/accounts", json={"name": "Anon Made This", "kind": "checking"}
    )
    assert created.status_code == 201, created.text
    assert (await client.get("/api/identity")).json()["display_name"] == "Anon Admin"


async def test_a_readonly_anonymous_role_refuses_the_same_write(
    client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Configured the other way, the unproxied request writes nothing (#0193)."""
    monkeypatch.setattr(config_module.settings, "identity_anonymous_role", "ReadOnly")
    refused = await client.post(
        "/api/accounts", json={"name": "Anon Tried", "kind": "checking"}
    )
    assert refused.status_code == 403
    assert refused.json() == {"detail": READ_ONLY_REFUSAL}
    assert await _accounts() == []
    assert (await client.get("/api/identity")).json() == {
        "display_name": "Anon ReadOnly",
        "role": "ReadOnly",
        "asserted": False,
    }


async def test_read_only_reads_and_operational_writes_still_work(client) -> None:
    created = await client.post(
        "/api/accounts", json={"name": "Readable", "kind": "checking"}, headers=ADMIN
    )
    account_id = created.json()["id"]

    listed = await client.get("/api/accounts", headers=READ_ONLY)
    assert listed.status_code == 200
    assert [a["name"] for a in listed.json()] == ["Readable"]

    detail = await client.get(f"/api/accounts/{account_id}", headers=READ_ONLY)
    assert detail.status_code == 200

    search = await client.get(
        "/api/ledger/search", params={"account_id": account_id}, headers=READ_ONLY
    )
    assert search.status_code == 200

    selection = await client.post(
        "/api/ledger/search/label-selection",
        json={"filters": {"account_id": account_id}, "mode": "all"},
        headers=READ_ONLY,
    )
    assert selection.status_code != 403

    # Agent-tool settings are operational state, not a financial record.
    settings_patch = await client.patch(
        "/api/settings/agent-tools",
        json={"query_financial_data_enabled": False},
        headers=READ_ONLY,
    )
    assert settings_patch.status_code == 200


async def test_read_only_write_leaves_no_row_on_every_financial_surface(
    client,
) -> None:
    created = await client.post(
        "/api/accounts", json={"name": "Guarded", "kind": "checking"}, headers=ADMIN
    )
    account_id = created.json()["id"]

    refusals = [
        await client.post(
            f"/api/accounts/{account_id}/ledger",
            json={"date": "2026-01-01", "amount": "-10.00", "payee": "X"},
            headers=READ_ONLY,
        ),
        await client.post("/api/labels", json={"name": "nope"}, headers=READ_ONLY),
        await client.post("/api/payees", json={"name": "nope"}, headers=READ_ONLY),
        await client.patch(
            f"/api/accounts/{account_id}",
            json={"name": "renamed"},
            headers=READ_ONLY,
        ),
        await client.delete(f"/api/accounts/{account_id}", headers=READ_ONLY),
    ]
    assert [resp.status_code for resp in refusals] == [403] * 5

    async with SessionFactory() as session:
        entries = (
            await session.execute(text("SELECT count(*) FROM ledger_entries"))
        ).scalar()
        labels = (await session.execute(text("SELECT count(*) FROM labels"))).scalar()
        payees = (await session.execute(text("SELECT count(*) FROM payees"))).scalar()
    assert (entries, labels, payees) == (0, 0, 0)
    assert [account.name for account in await _accounts()] == ["Guarded"]


async def test_read_only_cannot_approve_a_pending_grant_but_may_deny_it(
    client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A grant left pending by an Admin session closes the path from both ends."""
    import app.api.chat as chat_api
    from app.chat_grant import ApprovalProposal

    async with SessionFactory() as session:
        chat_session = ChatSession(title="t", search_enabled=False, tools_enabled=True)
        session.add(chat_session)
        await session.flush()
        turn = ChatTurn(session_id=chat_session.id, status=ChatTurnStatus.ACTIVE)
        session.add(turn)
        await session.commit()
        turn_id = turn.id

    approvals = chat_api._approvals()
    grant_id = approvals.new_grant_id()
    approvals.register(
        grant_id,
        ApprovalProposal(
            grant_id=grant_id,
            tool="create_ledger_entry",
            description="add an entry",
            safety_verdict="safe",
            requires_care=False,
            turn_id=turn_id,
            changes={"columns": ["Change"], "rows": [["add an entry"]]},
        ),
    )

    refused = await client.post(
        f"/api/chat/grants/{grant_id}/approved", headers=READ_ONLY
    )
    assert refused.status_code == 403
    assert refused.json() == {"detail": READ_ONLY_REFUSAL}
    # Still pending: the refusal resolved nothing.
    assert approvals.get_proposal(grant_id) is not None

    denied = await client.post(f"/api/chat/grants/{grant_id}/denied", headers=READ_ONLY)
    assert denied.status_code == 200
    assert denied.json() == {"status": "ok"}
