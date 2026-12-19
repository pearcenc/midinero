"""Real Streamable HTTP sessions and client callbacks on a disposable database."""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
import uvicorn
from conftest import delete_tables
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from pydantic_ai.toolsets import FunctionToolset
from sqlalchemy import select
from starlette.routing import Route

from app import main, sandbox, settings_file
from app import repositories as repo
from app.agent_tools import register_data_tools
from app.config import settings
from app.db import SessionFactory
from app.mcp_server import McpEndpoint, container_endpoint
from app.models import ChatSession, ChatToolCall
from app.sql_query import financial_query_available

TOKEN = "disposable-test-token-for-midinero-mcp"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
pytestmark = pytest.mark.integration


@pytest.fixture
async def endpoint(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[str]:
    async with SessionFactory() as session:
        await delete_tables(
            session,
            {
                "labels",
                "chat_sessions",
                "chat_tool_calls",
                "chat_report_revisions",
                "chat_reports",
            },
        )
        await session.commit()

    endpoint = McpEndpoint(settings, TOKEN.encode())
    route = Route("/mcp", endpoint, methods=["GET", "POST", "DELETE"])
    monkeypatch.setattr(main, "mcp_endpoint", endpoint)
    monkeypatch.setattr(main.app.router, "routes", [route, *main.app.router.routes])
    monkeypatch.setattr(settings, "identity_anonymous_role", "ReadOnly")
    config = uvicorn.Config(main.app, log_level="error", ws="none", proxy_headers=False)
    server = uvicorn.Server(config)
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
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=5)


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


def test_container_opt_in_and_desktop_exclusion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("MIDINERO_CONTAINER", raising=False)
    monkeypatch.delenv("MIDINERO_DESKTOP", raising=False)
    assert container_endpoint(settings.model_copy(update={"mcp_enabled": True})) is None
    monkeypatch.setenv("MIDINERO_CONTAINER", "1")
    assert (
        container_endpoint(settings.model_copy(update={"mcp_enabled": False})) is None
    )
    enabled = settings.model_copy(update={"mcp_enabled": True})
    with pytest.raises(RuntimeError, match="readable MIDINERO_MCP_TOKEN_FILE"):
        container_endpoint(enabled)
    token_file = tmp_path / "bearer"
    token_file.write_text("short")
    enabled.mcp_token_file = str(token_file)
    with pytest.raises(RuntimeError, match="valid bearer token"):
        container_endpoint(enabled)
    token_file.write_text(TOKEN + "\n")
    assert container_endpoint(enabled) is not None
    monkeypatch.setenv("MIDINERO_DESKTOP", "1")
    assert container_endpoint(enabled) is None


async def test_transport_requires_bearer_and_rejects_all_origins(endpoint: str) -> None:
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
        assert (await http.get("/api/chat/sessions")).status_code == 200


async def test_disabled_transport_is_absent() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://test"
    ) as http:
        assert (await http.post("/mcp", headers=AUTH)).status_code == 404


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
