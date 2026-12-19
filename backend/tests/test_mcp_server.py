"""Real Streamable HTTP sessions and client callbacks on a disposable database."""

from __future__ import annotations

import asyncio
import hashlib
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import uvicorn
from conftest import delete_tables
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from pydantic_ai.toolsets import FunctionToolset
from sqlalchemy import select
from starlette.routing import Route

from app import (
    backup,
    live_updates,
    main,
    mcp_server,
    runtime_settings,
    sandbox,
    sandbox_hosts,
    services,
    settings_file,
)
from app import repositories as repo
from app.agent_tools import register_data_tools
from app.config import settings
from app.db import SessionFactory
from app.mcp_server import McpEndpoint, container_endpoint, token_verifier
from app.models import ChatSession, ChatToolCall, EntryKind, McpAccess
from app.serve import AppServer
from app.sql_query import financial_query_available

TOKEN = "A" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ADMIN = {"X-Tailscale-User-LoginName": "synthetic-admin", "X-Midinero-Settings": "1"}
MCP_SETTINGS = "/api/settings/mcp"
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "capacity-test", "version": "1"},
    },
}
pytestmark = pytest.mark.integration


@pytest.fixture
async def running_server(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> AsyncIterator[tuple[str, AppServer, asyncio.Task[None]]]:
    monkeypatch.setattr(live_updates, "POLL_SECONDS", 0.025)
    monkeypatch.setattr(live_updates, "HEARTBEAT_SECONDS", 0.1)
    monkeypatch.setenv("MIDINERO_APP_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "backup_dir", str(tmp_path / "backups"))
    async with SessionFactory() as session:
        await delete_tables(
            session,
            {
                "labels",
                "mcp_access",
                "chat_sessions",
                "chat_tool_calls",
                "chat_report_revisions",
                "chat_reports",
            },
        )
        await session.commit()

    monkeypatch.setenv("MIDINERO_CONTAINER", "1")
    monkeypatch.delenv("MIDINERO_DESKTOP", raising=False)
    endpoint = McpEndpoint(settings)
    route = Route("/mcp", endpoint, methods=["GET", "POST", "DELETE"])
    monkeypatch.setattr(main, "mcp_endpoint", endpoint)
    monkeypatch.setattr(main.app.router, "routes", [route, *main.app.router.routes])
    monkeypatch.setattr(settings, "identity_anonymous_role", "ReadOnly")
    monkeypatch.setattr(settings, "identity_roles", "synthetic-admin=Admin")
    async with serve() as running:
        yield running


@asynccontextmanager
async def serve():
    config = uvicorn.Config(main.app, log_level="error", ws="none", proxy_headers=False)
    server = AppServer(config)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if task.done():
                        task.result()
                        pytest.fail("Uvicorn exited during startup")
                    await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{listener.getsockname()[1]}", server, task
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=5)


@pytest.fixture
async def endpoint(running_server: tuple[str, AppServer, asyncio.Task[None]]) -> str:
    async with SessionFactory() as session:
        assert await repo.update_mcp_access(
            session,
            expected=None,
            generation=uuid4(),
            verifier=token_verifier(TOKEN),
        )
        await session.commit()
    return running_server[0]


@asynccontextmanager
async def client(base: str, *, elicit=None, headers=AUTH):
    async with (
        httpx.AsyncClient(headers=headers, trust_env=False) as http,
        streamable_http_client(f"{base}/mcp", http_client=http) as (reads, writes, sid),
        ClientSession(reads, writes, elicitation_callback=elicit) as connected,
    ):
        initialized = await connected.initialize()
        assert initialized.protocolVersion == "2025-11-25"
        assert initialized.serverInfo.name == "midinero"
        assert sid()
        yield connected, sid


def payload(result: types.CallToolResult) -> str:
    assert isinstance(result.content[0], types.TextContent)
    return result.content[0].text


def test_container_default_kill_switch_and_desktop_exclusion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MIDINERO_CONTAINER", raising=False)
    monkeypatch.delenv("MIDINERO_DESKTOP", raising=False)
    monkeypatch.delenv("MIDINERO_MCP_ENABLED", raising=False)
    base = type(settings)(_env_file=None)
    assert base.mcp_enabled
    assert container_endpoint(base) is None
    monkeypatch.setenv("MIDINERO_CONTAINER", "1")
    assert container_endpoint(base) is not None
    assert container_endpoint(base.model_copy(update={"mcp_enabled": False})) is None
    monkeypatch.setenv("MIDINERO_DESKTOP", "1")
    assert container_endpoint(base) is None


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def issue(http: httpx.AsyncClient, generation: str | None) -> dict:
    response = await http.post(
        f"{MCP_SETTINGS}/token", json={"generation": generation}, headers=ADMIN
    )
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


async def test_settings_issue_rotate_and_authenticate_across_restart(
    running_server,
) -> None:
    endpoint, server, task = running_server
    async with httpx.AsyncClient(base_url=endpoint, trust_env=False) as http:
        status = (await http.get(MCP_SETTINGS)).json()
        assert status == {
            "available": True,
            "configured": False,
            "generation": None,
        }
        assert (await http.get("/mcp", headers=AUTH)).status_code == 401
        first = await issue(http, None)
        assert first["configured"]
        async with client(endpoint, headers=bearer(first["token"])) as (mcp, sid):
            assert (await mcp.list_tools()).tools
            old_session = sid()
            second = await issue(http, first["generation"])
            assert second["token"] != first["token"]
            for method in ("GET", "POST", "DELETE"):
                assert (
                    await http.request(
                        method,
                        "/mcp",
                        headers={
                            **bearer(first["token"]),
                            "Mcp-Session-Id": old_session,
                        },
                    )
                ).status_code == 401
                assert (
                    await http.request(
                        method,
                        "/mcp",
                        headers={
                            **bearer(second["token"]),
                            "Mcp-Session-Id": old_session,
                        },
                    )
                ).status_code == 404
        for path in (MCP_SETTINGS, "/api/settings/application", "/api/settings/system"):
            response = await http.get(path)
            assert response.status_code == 200
            for credential in (first, second):
                assert credential["token"] not in response.text
                assert token_verifier(credential["token"]).hex() not in response.text
    async with SessionFactory() as session:
        rows = (await session.scalars(select(McpAccess))).all()
        assert len(rows) == 1
        assert rows[0].verifier == hashlib.sha256(second["token"].encode()).digest()
        assert rows[0].generation.hex == second["generation"].replace("-", "")
    server.should_exit = True
    await asyncio.wait_for(asyncio.shield(task), 5)
    async with (
        serve() as (restarted, _, _),
        client(restarted, headers=bearer(second["token"])) as (mcp, _),
    ):
        assert (await mcp.list_tools()).tools


async def test_rotation_retires_full_generation_with_active_sse(running_server) -> None:
    endpoint, _, _ = running_server
    async with httpx.AsyncClient(base_url=endpoint, trust_env=False) as http:
        first = await issue(http, None)
        headers = {
            **bearer(first["token"]),
            "Accept": "application/json, text/event-stream",
            "Mcp-Protocol-Version": "2025-11-25",
        }
        session_ids = []
        for _ in range(16):
            started = await http.post("/mcp", json=INITIALIZE, headers=headers)
            assert started.status_code == 200
            session_ids.append(started.headers["Mcp-Session-Id"])
        assert (
            await http.post("/mcp", json=INITIALIZE, headers=headers)
        ).status_code == 503

        async with http.stream(
            "GET",
            "/mcp",
            headers={**headers, "Mcp-Session-Id": session_ids[0]},
        ) as old_stream:
            assert old_stream.status_code == 200
            assert old_stream.headers["content-type"].startswith("text/event-stream")
            second = await issue(http, first["generation"])
            # The server closes the old stream without waiting for the client.
            async with asyncio.timeout(4):
                assert await old_stream.aread() == b""
                async with client(endpoint, headers=bearer(second["token"])) as (
                    mcp,
                    _,
                ):
                    assert (await mcp.list_tools()).tools


async def test_retirement_while_sdk_waits_for_request_body(running_server) -> None:
    endpoint, _, _ = running_server
    receiving = asyncio.Event()
    resume = asyncio.Event()

    async def paused_app(scope, receive, send):
        async def paused_receive():
            receiving.set()
            await resume.wait()
            return await receive()

        await main.app(scope, paused_receive, send)

    async with (
        httpx.AsyncClient(base_url=endpoint, trust_env=False) as http,
        httpx.AsyncClient(
            base_url="http://test", transport=httpx.ASGITransport(app=paused_app)
        ) as paused,
    ):
        first = await issue(http, None)
        auth = bearer(first["token"])
        async with client(endpoint, headers=auth) as (_, sid):
            waiting = asyncio.create_task(
                paused.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 10, "method": "tools/list"},
                    headers={
                        **auth,
                        "Accept": "application/json, text/event-stream",
                        "Mcp-Session-Id": sid(),
                        "Mcp-Protocol-Version": "2025-11-25",
                    },
                )
            )
            try:
                async with asyncio.timeout(4):
                    await receiving.wait()
                    second = await issue(http, first["generation"])
                    async with client(endpoint, headers=bearer(second["token"])) as (
                        mcp,
                        _,
                    ):
                        assert (await mcp.list_tools()).tools
            finally:
                resume.set()
            response = await asyncio.wait_for(waiting, timeout=4)
            assert response.status_code == 404


async def test_retirement_after_sdk_admits_initialization(
    running_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint, _, _ = running_server
    admitted = asyncio.Event()
    resume = asyncio.Event()
    stopped = asyncio.Event()
    manager_type = mcp_server.StreamableHTTPSessionManager
    old_manager = None
    original_open = manager_type._serve_opening_request
    original_run = manager_type.run

    async def paused_open(manager, *args):
        nonlocal old_manager
        if old_manager is None:
            old_manager = manager
            admitted.set()
            await resume.wait()
        await original_open(manager, *args)

    @asynccontextmanager
    async def observed_run(manager):
        async with original_run(manager):
            yield
        if manager is old_manager:
            stopped.set()

    # Pause at the SDK's post-admission await boundary, before it starts a task.
    monkeypatch.setattr(manager_type, "_serve_opening_request", paused_open)
    monkeypatch.setattr(manager_type, "run", observed_run)
    async with httpx.AsyncClient(base_url=endpoint, trust_env=False) as http:
        first = await issue(http, None)
        pending = asyncio.create_task(
            http.post(
                "/mcp",
                json=INITIALIZE,
                headers={
                    **bearer(first["token"]),
                    "Accept": "application/json, text/event-stream",
                },
            )
        )
        try:
            async with asyncio.timeout(4):
                await admitted.wait()
                second = await issue(http, first["generation"])
                await stopped.wait()
        finally:
            resume.set()
        assert (await asyncio.wait_for(pending, timeout=4)).status_code == 404
        async with client(endpoint, headers=bearer(second["token"])) as (mcp, _):
            assert (await mcp.list_tools()).tools


async def test_admin_csrf_and_concurrent_issuance(running_server) -> None:
    endpoint, _, _ = running_server
    async with httpx.AsyncClient(base_url=endpoint, trust_env=False) as http:
        url = f"{MCP_SETTINGS}/token"
        for headers in (
            {"X-Midinero-Settings": "1"},
            {"X-Tailscale-User-LoginName": "synthetic-admin"},
        ):
            assert (
                await http.post(url, json={"generation": None}, headers=headers)
            ).status_code == 403
        statuses = await asyncio.gather(
            *[
                http.post(url, json={"generation": None}, headers=ADMIN)
                for _ in range(2)
            ]
        )
        assert sorted(response.status_code for response in statuses) == [200, 409]
        first = next(
            response.json() for response in statuses if response.status_code == 200
        )
        statuses = await asyncio.gather(
            *[
                http.post(url, json={"generation": first["generation"]}, headers=ADMIN)
                for _ in range(2)
            ]
        )
        assert sorted(response.status_code for response in statuses) == [200, 409]
        async with SessionFactory() as session:
            rows = (await session.scalars(select(McpAccess))).all()
            winner = next(
                response.json() for response in statuses if response.status_code == 200
            )
            assert len(rows) == 1 and rows[0].verifier == token_verifier(
                winner["token"]
            )


async def test_rotation_after_client_acceptance_blocks_pending_write(
    running_server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoint, _, _ = running_server
    original = mcp_server._confirm

    async def defer_retirement(self, replaced):
        # Exercise the transaction check in the interval before transport teardown.
        pass

    monkeypatch.setattr(McpEndpoint, "retire_generation", defer_retirement)
    async with httpx.AsyncClient(base_url=endpoint, trust_env=False) as http:
        first = await issue(http, None)

        async def rotate_after_approval(*args):
            decision = await original(*args)
            assert decision == "approved"
            await issue(http, first["generation"])
            return decision

        async def accept(_, params):
            assert params.mode == "form"
            return types.ElicitResult(action="accept")

        monkeypatch.setattr(mcp_server, "_confirm", rotate_after_approval)
        async with client(endpoint, headers=bearer(first["token"]), elicit=accept) as (
            mcp,
            _,
        ):
            result = await mcp.call_tool(
                "create_label", {"name": "MCP pending rotation"}
            )
            assert result.isError and "MCP access changed" in payload(result)
    async with SessionFactory() as session:
        assert await repo.get_label_named(session, "MCP pending rotation") is None
        audit = await session.scalar(
            select(ChatToolCall).where(ChatToolCall.tool_name == "create_label")
        )
        assert audit is not None and not audit.executed


async def test_transport_requires_bearer_and_rejects_all_origins(
    endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    refreshed: list[None] = []
    refresh = runtime_settings.refresh

    async def tracked_refresh():
        refreshed.append(None)
        return await refresh()

    lookups: list[None] = []
    get_access = repo.get_mcp_access

    async def tracked_lookup(session):
        lookups.append(None)
        return await get_access(session)

    monkeypatch.setattr(repo, "get_mcp_access", tracked_lookup)
    monkeypatch.setattr(runtime_settings, "refresh", tracked_refresh)
    async with httpx.AsyncClient(base_url=endpoint, trust_env=False) as http:
        for method in ("POST", "GET", "DELETE"):
            assert (await http.request(method, "/mcp")).status_code == 401
            assert (
                await http.request(
                    method, "/mcp", headers={"Authorization": "Bearer wrong"}
                )
            ).status_code == 401
            for origin in ("null", "https://example.invalid", endpoint):
                response = await http.request(
                    method, "/mcp", headers={**AUTH, "Origin": origin}
                )
                assert response.status_code == 403
        assert not lookups
        assert (await http.get("/mcp", headers=bearer("B" * 43))).status_code == 401
        assert len(lookups) == 1
        assert (
            await http.get("/mcp", headers={**AUTH, "Mcp-Session-Id": "expired"})
        ).status_code == 404
        assert not refreshed
        assert (await http.get("/api/chat/sessions")).status_code == 200
        assert len(refreshed) == 1
    async with client(endpoint) as (mcp, _):
        assert (await mcp.list_tools()).tools
        assert len(refreshed) == 2


@pytest.mark.parametrize("mode", ["checkout", "desktop", "operator-disabled"])
async def test_unavailable_settings_and_transport(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    monkeypatch.setenv("MIDINERO_CONTAINER", "0" if mode == "checkout" else "1")
    monkeypatch.setenv("MIDINERO_DESKTOP", "1" if mode == "desktop" else "0")
    monkeypatch.setattr(settings, "mcp_enabled", mode != "operator-disabled")
    monkeypatch.setattr(settings, "identity_roles", "synthetic-admin=Admin")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://test"
    ) as http:
        assert (await http.post("/mcp", headers=AUTH)).status_code == 404
        assert (await http.get(MCP_SETTINGS)).json() == {
            "available": False,
            "configured": False,
            "generation": None,
        }
        assert (
            await http.post(
                f"{MCP_SETTINGS}/token", json={"generation": None}, headers=ADMIN
            )
        ).status_code == 404


async def test_catalog_tracks_role_sql_and_effective_sandbox(
    endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    read_only_headers = {**AUTH, "X-Tailscale-User-LoginName": "unmapped"}
    async with (
        client(endpoint) as (mcp, sid),
        client(endpoint, headers=read_only_headers) as (read_only, _),
    ):
        for backend, pyvisor_url, sql in (
            ("pyodide", "", True),
            ("pyvisor", "", False),
            ("pyvisor", "http://pyvisor.invalid", True),
        ):
            monkeypatch.setattr(settings, "pyvisor_base_url", pyvisor_url)
            settings_file.update({"sandbox_backend": backend})
            async with SessionFactory() as session:
                await repo.update_application_settings(
                    session, {"query_financial_data_enabled": sql}
                )
                await session.commit()
            for connected, write_tools in ((mcp, True), (read_only, False)):
                chat_tools = FunctionToolset()
                register_data_tools(
                    chat_tools,
                    sandbox_backend=sandbox.effective_backend(backend, settings),
                    query_financial_data_enabled=sql
                    and await financial_query_available(settings),
                    write_tools_enabled=write_tools,
                    image_input_enabled=True,
                )
                expected = {
                    tool.name: tool.function_schema.json_schema
                    for tool in chat_tools.tools.values()
                    if tool.name not in {"view_image", "open_import"}
                }
                listed = await connected.list_tools()
                assert {
                    tool.name: tool.inputSchema for tool in listed.tools
                } == expected
        error = await read_only.call_tool("create_label", {"name": "read-only attempt"})
        assert error.isError
        async with httpx.AsyncClient(trust_env=False) as http:
            wrong_role = await http.delete(
                f"{endpoint}/mcp",
                headers={**read_only_headers, "Mcp-Session-Id": sid()},
            )
            assert wrong_role.status_code == 404


async def test_approval_decline_cancel_and_accept_through_mcp(endpoint: str) -> None:
    names = ["mcp decline", "mcp cancel", "mcp invalid reply", "mcp accept"]
    replies = [
        types.ElicitResult(action="decline"),
        types.ElicitResult(action="cancel"),
        types.ElicitResult(action="accept", content={"name": "changed"}),
        types.ElicitResult(action="accept", content={}),
    ]
    actions = iter(zip(names, replies, strict=True))
    prompts = []

    async def elicit(_, params):
        assert params.mode == "form"
        name, reply = next(actions)
        assert name in params.message
        assert "create_label" in params.message
        assert "entire" in params.message
        async with SessionFactory() as session:
            assert await repo.get_label_named(session, name) is None
        prompts.append(params.message)
        return reply

    async with client(endpoint, elicit=elicit) as (mcp, _):
        invalid = await mcp.call_tool(
            "create_label", {"name": names[0], "approved": True}
        )
        assert invalid.isError and "Invalid tool arguments" in payload(invalid)
        blocked = await mcp.call_tool(
            "create_ledger_entry",
            {
                "account_id": 1,
                "date": "2026-12-19",
                "amount": "1.00",
                "kind": "transfer",
                "to_account_id": 1,
            },
        )
        assert blocked.isError and "must differ" in payload(blocked)
        assert not prompts
        for name, error in zip(names, [True, True, True, False], strict=True):
            result = await mcp.call_tool("create_label", {"name": name})
            assert result.isError is error, payload(result)
    assert len(prompts) == 4
    async with SessionFactory() as session:
        for name in names[:-1]:
            assert await repo.get_label_named(session, name) is None
        assert await repo.get_label_named(session, names[-1]) is not None
        audits = list(
            await session.scalars(select(ChatToolCall).order_by(ChatToolCall.id))
        )
        assert [(a.human_decision, a.executed, a.terminal_status) for a in audits] == [
            ("none", False, "blocked"),
            ("none", False, "blocked"),
            ("denied", False, "denied"),
            ("cancelled", False, "cancelled"),
            ("none", False, "blocked"),
            ("approval", True, "succeeded"),
        ]
        owner = await session.get(ChatSession, audits[-1].session_id)
        assert owner.mcp
        assert await repo.get_chat_session(session, owner.id) is None
        assert not await repo.list_chat_sessions(session)


async def test_no_elicitation_reads_and_fails_closed_for_writes(endpoint: str) -> None:
    async with client(endpoint) as (mcp, _):
        assert not (await mcp.call_tool("list_accounts")).isError
        failed = await mcp.call_tool("create_label", {"name": "needs form"})
        assert failed.isError and "supports form elicitation" in payload(failed)
    async with SessionFactory() as session:
        assert await repo.get_label_named(session, "needs form") is None
        audit = await session.scalar(
            select(ChatToolCall).where(ChatToolCall.tool_name == "create_label")
        )
        assert audit.human_decision == "none"
        assert audit.error_code == "elicitation_unavailable"


async def test_mcp_workspace_reports_and_upload_isolation(endpoint: str) -> None:
    async with SessionFactory() as session:
        chat = await repo.create_chat_session(
            session, title="ordinary chat", search_enabled=False
        )
        await session.commit()

    async with (
        httpx.AsyncClient(base_url=endpoint, trust_env=False) as browser,
        client(endpoint) as (mcp, _),
        client(endpoint) as (other, _),
    ):
        uploaded = await browser.post(
            f"/api/chat/sessions/{chat.id}/uploads",
            files={"files": ("statement.txt", b"private chat upload", "text/plain")},
        )
        assert uploaded.status_code == 201
        written = await mcp.call_tool(
            "write_file", {"path": "example.txt", "content": "temporary"}
        )
        assert not written.isError, payload(written)
        read = await mcp.call_tool("read_file", {"path": "example.txt"})
        assert read.structuredContent["content"] == "temporary"
        assert json.loads(payload(read)) == read.structuredContent
        if sandbox_hosts.host_status(settings).available:
            ran = await mcp.call_tool(
                "run_python", {"code": "print(open('/workspace/example.txt').read())"}
            )
            assert not ran.isError, payload(ran)
            assert ran.structuredContent["content"].strip() == "temporary"
        exported = await mcp.call_tool(
            "read_forecast", {"start": "2026-12-19", "end": "2026-12-20"}
        )
        assert not exported.isError, payload(exported)
        path = json.loads(payload(exported))["input"]["path"]
        assert not (await mcp.call_tool("read_file", {"path": path})).isError
        assert (await other.call_tool("read_file", {"path": path})).isError
        assert (await other.call_tool("read_file", {"path": "example.txt"})).isError
        assert (
            await mcp.call_tool("read_file", {"path": "uploads/statement.txt"})
        ).isError
        async with SessionFactory() as session:
            mcp_owner = await session.scalar(
                select(ChatSession)
                .join(ChatToolCall)
                .where(ChatToolCall.tool_name == "write_file")
            )
            assert sandbox.session_folder(settings, mcp_owner.uid, mcp=True).is_dir()
            assert not sandbox.session_folder(settings, mcp_owner.uid).exists()
        denied = await browser.post(
            f"/api/chat/sessions/{mcp_owner.id}/uploads",
            files={"files": ("statement.txt", b"another private upload", "text/plain")},
        )
        assert denied.status_code == 404
        assert (
            await browser.get(f"/api/chat/sessions/{mcp_owner.id}/messages")
        ).status_code == 404
        result = await mcp.call_tool(
            "report_write",
            {
                "content": "<!doctype html><html><head><title>MCP</title></head><body><p>Example</p></body></html>"
            },
        )
        assert not result.isError, payload(result)
        report = json.loads(payload(result))
        assert report["render"]["status"] == "not_rendered"
        assert (
            await browser.get(f"/api/chat/sessions/{mcp_owner.id}/report")
        ).status_code == 404
        assert not (await mcp.call_tool("report_read")).isError
        assert json.loads(payload(await other.call_tool("report_read"))) == {
            "ok": True,
            "exists": False,
        }
    assert sandbox.session_folder(settings, chat.uid).is_dir()
    async with asyncio.timeout(3):
        while sandbox.session_folder(settings, mcp_owner.uid, mcp=True).exists():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("tool", ["enter_recurring", "skip_recurring"])
async def test_recurring_approval_cannot_advance_a_different_occurrence(
    endpoint: str, tool: str
) -> None:
    async with SessionFactory() as session:
        account = await repo.create_account(
            session,
            name=f"MCP recurring race {tool}",
            kind="checking",
            institution_name=None,
        )
        payee = await repo.create_payee(session, f"MCP bill {tool}")
        item = await services.create_recurring(
            session,
            kind="bill",
            account_id=account.id,
            payee_id=payee.id,
            amount="10.00",
            frequency="monthly",
            next_date=date(2026, 12, 1),
            remaining_count=4,
            memo=None,
        )
        reviewed = await repo.get_pending_occurrence(session, item.id)
        assert reviewed is not None
    advanced_ids = []

    async def elicit(_, params):
        assert reviewed.due_date.isoformat() in params.message
        async with SessionFactory() as session:
            concurrent = await repo.get_recurring(session, item.id)
            await services.skip_recurring(
                session, concurrent, "earliest", date(2026, 12, 19)
            )
            advanced_ids.append(
                (await repo.get_pending_occurrence(session, item.id)).id
            )
        return types.ElicitResult(action="accept")

    if tool == "enter_recurring":
        args = {
            "item_id": item.id,
            "account_id": account.id,
            "amount": "10.00",
            "payee_id": payee.id,
            "date": "2026-12-01",
        }
    else:
        args = {"item_id": item.id, "mode": "earliest"}
    async with client(endpoint, elicit=elicit) as (mcp, _):
        result = await mcp.call_tool(tool, args)
        assert result.isError and "fresh confirmation" in payload(result)
    async with SessionFactory() as session:
        pending = await repo.get_pending_occurrence(session, item.id)
        assert [pending.id] == advanced_ids
        assert (await repo.get_recurring(session, item.id)).remaining_count == 3


@pytest.mark.parametrize("change", ["other_leg", "recurring"])
async def test_delete_reviews_transfer_and_linked_series_state(
    endpoint: str, change: str
) -> None:
    async with SessionFactory() as session:
        source = await repo.create_account(
            session, name=f"MCP source {change}", kind="checking", institution_name=None
        )
        destination = await repo.create_account(
            session,
            name=f"MCP destination {change}",
            kind="checking",
            institution_name=None,
        )
        item = await services.create_recurring(
            session,
            kind="bill",
            account_id=source.id,
            to_account_id=destination.id,
            amount="10.00",
            frequency="monthly",
            next_date=date(2026, 12, 1),
            remaining_count=4,
            memo=None,
        )
        original = await repo.get_pending_occurrence(session, item.id)
        await services.enter_recurring(
            session,
            item,
            account_id=source.id,
            entry_date=date(2026, 12, 1),
            amount="10.00",
            memo=None,
            check_num=None,
        )
        entry_id = original.ledger_entry_id
        transfer = await repo.get_transfer_for_entry(session, entry_id)

    async def elicit(_, params):
        assert f"#{transfer.from_entry_id} on MCP source" in params.message
        assert f"#{transfer.to_entry_id} on MCP destination" in params.message
        assert "Reopen occurrence" in params.message
        assert "Remove successor occurrence" in params.message
        assert (
            "Derived reconciliation proposals may change across this account"
            in params.message
        )
        assert (
            "Accepted payments outside the reviewed changes are preserved"
            in params.message
        )
        async with SessionFactory() as session:
            if change == "other_leg":
                mate = await repo.get_ledger_entry(session, transfer.to_entry_id)
                mate.memo = "Changed during review"
                await session.commit()
            else:
                concurrent = await repo.get_recurring(session, item.id)
                await services.enter_recurring(
                    session,
                    concurrent,
                    account_id=source.id,
                    entry_date=date(2027, 1, 1),
                    amount="10.00",
                    memo=None,
                    check_num=None,
                )
        return types.ElicitResult(action="accept")

    async with client(endpoint, elicit=elicit) as (mcp, _):
        result = await mcp.call_tool(
            "delete_ledger_entry", {"entry_id": entry_id, "account_id": source.id}
        )
        assert result.isError and "fresh confirmation" in payload(result)
    async with SessionFactory() as session:
        assert await repo.get_ledger_entry(session, transfer.from_entry_id) is not None
        assert await repo.get_ledger_entry(session, transfer.to_entry_id) is not None


async def test_write_rolls_back_if_success_audit_cannot_commit(
    endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = repo.update_chat_tool_call_decision

    async def fail_success(session, call_id, *, executed, **kwargs):
        if executed:
            # The service has called commit, but neither effect is visible yet.
            async with SessionFactory() as observer:
                assert (
                    await repo.get_label_named(observer, "MCP audit rollback") is None
                )
            raise RuntimeError("synthetic audit failure")
        await original(session, call_id, executed=executed, **kwargs)

    async def accept(_, params):
        return types.ElicitResult(action="accept")

    monkeypatch.setattr(repo, "update_chat_tool_call_decision", fail_success)
    async with client(endpoint, elicit=accept) as (mcp, _):
        result = await mcp.call_tool("create_label", {"name": "MCP audit rollback"})
        assert result.isError and "synthetic audit failure" in payload(result)
    async with SessionFactory() as session:
        assert await repo.get_label_named(session, "MCP audit rollback") is None
        audit = await session.scalar(
            select(ChatToolCall).where(ChatToolCall.tool_name == "create_label")
        )
        assert not audit.executed and audit.terminal_status == "failed"


async def test_transfer_edit_reviews_both_legs_and_refuses_a_concurrent_change(
    endpoint: str,
) -> None:
    async with SessionFactory() as session:
        source = await repo.create_account(
            session, name="MCP edit source", kind="checking", institution_name=None
        )
        destination = await repo.create_account(
            session, name="MCP edit destination", kind="checking", institution_name=None
        )
        entry = await services.create_ledger_entry(
            session,
            source.id,
            services.build_edit(date(2026, 12, 1), "10.00", "Transfer", None, None),
            kind=EntryKind.TRANSFER,
            to_account_id=destination.id,
        )
        transfer = await repo.get_transfer_for_entry(session, entry.id)
    calls = []

    async def elicit(_, params):
        assert f"#{transfer.from_entry_id} on MCP edit source" in params.message
        assert f"#{transfer.to_entry_id} on MCP edit destination" in params.message
        assert '"-10.00", "-15.00"' in params.message
        assert '"10.00", "15.00"' in params.message
        if not calls:
            async with SessionFactory() as session:
                mate = await repo.get_ledger_entry(session, transfer.to_entry_id)
                await services.update_ledger_entry(
                    session, mate, {"memo": "Concurrent edit"}
                )
        calls.append(params.message)
        return types.ElicitResult(action="accept")

    args = {"entry_id": entry.id, "account_id": source.id, "amount": "15.00"}
    async with client(endpoint, elicit=elicit) as (mcp, _):
        stale = await mcp.call_tool("update_ledger_entry", args)
        assert stale.isError and "fresh confirmation" in payload(stale)
        async with SessionFactory() as session:
            assert (
                str((await repo.get_ledger_entry(session, entry.id)).amount) == "-10.00"
            )
            mate = await repo.get_ledger_entry(session, transfer.to_entry_id)
            assert str(mate.amount) == "10.00"
            assert mate.memo == "Concurrent edit"
        accepted = await mcp.call_tool("update_ledger_entry", args)
        assert not accepted.isError, payload(accepted)
    assert len(calls) == 2
    async with SessionFactory() as session:
        assert str((await repo.get_ledger_entry(session, entry.id)).amount) == "-15.00"
        mate = await repo.get_ledger_entry(session, transfer.to_entry_id)
        assert str(mate.amount) == "15.00"
        assert mate.memo == "Concurrent edit"


async def test_batch_label_review_detects_an_edit_while_eliciting(
    endpoint: str,
) -> None:
    async with SessionFactory() as session:
        account = await repo.create_account(
            session, name="MCP batch account", kind="checking", institution_name=None
        )
        approved = await repo.create_label(session, "MCP batch target")
        concurrent = await repo.create_label(session, "MCP concurrent label")
        entry = await services.create_ledger_entry(
            session,
            account.id,
            services.build_edit(date(2026, 12, 1), "10.00", "Batch row", None, None),
        )

    async def elicit(_, params):
        assert "MCP batch target" in params.message
        assert "[none]" in params.message
        async with SessionFactory() as session:
            await repo.set_entry_label(session, entry.id, concurrent.id)
            await session.commit()
        return types.ElicitResult(action="accept")

    async with client(endpoint, elicit=elicit) as (mcp, _):
        result = await mcp.call_tool(
            "set_labels_batch",
            {"assignments": [{"label_id": approved.id, "entry_ids": [entry.id]}]},
        )
        assert result.isError and "fresh confirmation" in payload(result)
    async with SessionFactory() as session:
        assert (
            await repo.get_ledger_entry(session, entry.id)
        ).label_id == concurrent.id


async def test_legacy_unpaired_transfer_can_edit_memo_and_label(endpoint: str) -> None:
    async with SessionFactory() as session:
        account = await repo.create_account(
            session, name="MCP legacy account", kind="checking", institution_name=None
        )
        destination = await repo.create_account(
            session,
            name="MCP legacy destination",
            kind="checking",
            institution_name=None,
        )
        label = await repo.create_label(session, "MCP legacy label")
        entry = await repo.create_ledger_entry(
            session,
            account_id=account.id,
            entry_date=date(2026, 12, 1),
            amount=Decimal("-10.00"),
            payee="Legacy transfer",
            memo="Original memo",
            check_num=None,
            kind=EntryKind.TRANSFER,
        )
        await session.commit()
    prompts = []

    async def elicit(_, params):
        prompts.append(params.message)
        assert "Original memo" in params.message
        assert "Updated memo" in params.message
        assert "MCP legacy label" in params.message
        return types.ElicitResult(action="accept")

    args = {"entry_id": entry.id, "account_id": account.id}
    async with client(endpoint, elicit=elicit) as (mcp, _):
        requires_pair = await mcp.call_tool(
            "update_ledger_entry",
            {**args, "kind": "transfer", "to_account_id": destination.id},
        )
        assert requires_pair.isError
        assert "requires two linked ledger entries" in payload(requires_pair)
        assert not prompts
        result = await mcp.call_tool(
            "update_ledger_entry",
            {**args, "memo": "Updated memo", "label_id": label.id},
        )
        assert not result.isError, payload(result)
    assert len(prompts) == 1
    async with SessionFactory() as session:
        updated = await repo.get_ledger_entry(session, entry.id)
        assert updated.memo == "Updated memo" and updated.label_id == label.id
        assert updated.kind == EntryKind.TRANSFER
        assert await repo.get_transfer_for_entry(session, entry.id) is None


async def _revision(lines: AsyncIterator[str]) -> tuple[str, int, int]:
    async with asyncio.timeout(4):
        async for line in lines:
            if line.startswith("data: "):
                epoch, database, runtime = line[6:].split("/")
                assert len(epoch) == 32
                return epoch, int(database), int(runtime)
    raise AssertionError("revision stream ended")


async def _quiet_heartbeats(lines: AsyncIterator[str], count: int = 3) -> None:
    async with asyncio.timeout(4):
        async for line in lines:
            assert not line.startswith("data: "), line
            if line == ": keepalive":
                count -= 1
                if not count:
                    return
    raise AssertionError("revision stream ended")


async def _has_live_label(browser: httpx.AsyncClient, name: str) -> bool:
    labels = (await browser.get("/api/labels")).json()
    return any(label["name"] == name for label in labels)


async def test_live_updates_across_http_mcp_and_local_runtime(
    endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "identity_anonymous_role", "Admin")

    async with (
        httpx.AsyncClient(base_url=endpoint, trust_env=False) as browser,
        httpx.AsyncClient(base_url=endpoint, trust_env=False) as other,
        browser.stream("GET", "/api/live-updates") as first,
        other.stream("GET", "/api/live-updates") as second,
    ):
        assert first.status_code == second.status_code == 200
        assert first.headers["content-type"].startswith("text/event-stream")
        assert first.headers["cache-control"] == "no-store"
        left, right = first.aiter_lines(), second.aiter_lines()
        initial = await _revision(left)
        assert await _revision(right) == initial

        epoch, db, runtime = initial
        created = await browser.post("/api/labels", json={"name": "Live browser"})
        assert created.status_code == 201
        db += 1
        assert await _revision(left) == await _revision(right) == (epoch, db, runtime)

        async with SessionFactory() as session:
            await repo.create_label(session, "Live rolled back")
            await session.rollback()
        for path in (
            "/api/settings/application",
            "/api/settings/agent-tools",
            "/api/settings/grid-layouts",
            "/api/labels",
        ):
            assert (await browser.get(path)).status_code == 200
        await _quiet_heartbeats(left)
        await _quiet_heartbeats(right)

        async with SessionFactory() as session:
            await repo.create_label(session, "Live repository")
            await session.commit()
        db += 1
        assert await _revision(left) == await _revision(right) == (epoch, db, runtime)

        before_write = db

        async def approve(_, params):
            nonlocal before_write
            assert params.mode == "form"
            assert not await _has_live_label(other, "Live MCP")
            _, before_write, _ = await _revision(left)
            return types.ElicitResult(action="accept", content={})

        async with client(endpoint, elicit=approve) as (mcp, _):
            result = await mcp.call_tool("create_label", {"name": "Live MCP"})
            assert not result.isError, payload(result)
        observed = await _revision(left)
        assert observed[0] == epoch and observed[1] > before_write
        assert await _has_live_label(other, "Live MCP")
        await first.aclose()
        await second.aclose()
        async with SessionFactory() as session:
            await repo.create_label(session, "Live disconnected")
            await session.commit()
        # The next poll advertises the pending commit even when reconnect
        # arrives before that poll has sampled SQLite.
        async with other.stream(
            "GET",
            "/api/live-updates",
            headers={"Last-Event-ID": "/".join(map(str, observed))},
        ) as reconnected:
            lines = reconnected.aiter_lines()
            epoch, db, runtime = await _revision(lines)
            if db == observed[1]:
                epoch, db, runtime = await _revision(lines)
            assert db > observed[1]
            response = await browser.post("/api/settings/help/bills/dismiss")
            assert response.json() == {"dismissed": ["bills"]}
            runtime += 1
            assert await _revision(lines) == (epoch, db, runtime)
            copied = await backup.take_automatic_backup("pre-import")
            assert copied.status == "ok"
            runtime += 1
            assert await _revision(lines) == (epoch, db, runtime)
            assert (await other.get("/api/backups")).json()["latest"] == copied.name


async def test_live_client_does_not_delay_server_shutdown(
    running_server: tuple[str, AppServer, asyncio.Task[None]],
) -> None:
    endpoint, server, task = running_server
    async with (
        httpx.AsyncClient(base_url=endpoint, trust_env=False) as browser,
        browser.stream("GET", "/api/live-updates") as response,
    ):
        lines = response.aiter_lines()
        await _revision(lines)
        server.should_exit = True
        await asyncio.wait_for(asyncio.shield(task), 3)
        assert [line async for line in lines if line] == []


async def test_live_settings_and_database_survive_a_broken_codex_profile(
    endpoint: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(profile))
    (profile / "config.toml").write_text('model = "synthetic"')
    # This syntactically valid token has an out-of-range numeric expiry.
    (profile / "auth.json").write_text(
        json.dumps(
            {
                "auth_mode": "chatgpt",
                "tokens": {
                    "access_token": "e30.eyJleHAiOjFlMzAwfQ.sig",
                    "account_id": "synthetic",
                },
            }
        )
    )
    async with (
        httpx.AsyncClient(base_url=endpoint, trust_env=False) as browser,
        browser.stream("GET", "/api/live-updates") as response,
    ):
        lines = response.aiter_lines()
        epoch, db, runtime = await _revision(lines)

        def bad_profile() -> None:
            raise ValueError("synthetic profile failure")

        # Keep a runtime source faulty while checking independent revisions.
        monkeypatch.setattr(live_updates.codex_profile, "load", bad_profile)
        (profile / "config.toml").write_text('model = "synthetic-updated"')
        assert (
            await browser.post("/api/settings/help/bills/dismiss")
        ).status_code == 200
        assert await _revision(lines) == (epoch, db, runtime + 1)

        async with SessionFactory() as session:
            await repo.create_label(session, "Live despite broken profile")
            await session.commit()
        assert await _revision(lines) == (epoch, db + 1, runtime + 1)
