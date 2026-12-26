"""Outgoing MCP settings, discovery allowlist, and per-call approval."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from app import chat_mcp, settings_file
from app.chat_grant import PendingApprovalBroker, WriteDenied
from app.main import app


@pytest.mark.parametrize("decision", ["approved", "denied"])
async def test_chat_mcp_settings_and_tool_call(monkeypatch, decision):
    server = FastMCP("test")
    calls = []

    @server.tool()
    def echo(text: str) -> str:
        calls.append(text)
        return text

    @server.tool()
    def hidden() -> str:
        return "hidden"

    @asynccontextmanager
    async def connect(_service):
        async with create_connected_server_and_client_session(server) as session:
            yield session

    monkeypatch.setattr(chat_mcp, "connect", connect)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        body = {
            "name": "Test",
            "url": "https://test.example/mcp",
            "enabled": True,
            "transport": "streamable_http",
            "tools": ["echo"],
        }
        discovered = await client.post("/api/settings/chat-mcp/discover", json=body)
        assert discovered.json() == ["echo", "hidden"]
        created = await client.post("/api/settings/chat-mcp", json=body)
        assert created.status_code == 201
        service = chat_mcp.Service.model_validate(created.json())
        assert (await client.get("/api/settings/chat-mcp")).json() == [created.json()]
        assert settings_file.values()["chat_mcp_services"] == [created.json()]

        async def approve(proposal):
            assert proposal.changes["rows"][0][1:] == ["echo", '{"text": "hello"}']
            assert calls == []
            return decision

        runtime = SimpleNamespace(
            audit=SimpleNamespace(
                record_start=AsyncMock(return_value=1), record_decision=AsyncMock()
            ),
            approvals=PendingApprovalBroker(request_decision=approve),
            turn_id=1,
            write_lock=asyncio.Lock(),
            emit=AsyncMock(),
        )
        toolset = chat_mcp.ChatMcpToolset(service)
        name = f"{toolset.id}_echo"

        def model(messages, info):
            assert [tool.name for tool in info.function_tools] == [name]
            for part in messages[-1].parts:
                if isinstance(part, ToolReturnPart):
                    assert "hello" in part.content
                    return ModelResponse(parts=[TextPart("done")])
            return ModelResponse(parts=[ToolCallPart(name, {"text": "hello"})])

        agent = Agent(FunctionModel(model), toolsets=[toolset])
        if decision == "approved":
            response = await agent.run("Call echo", deps=runtime)
            assert response.output == "done"
            assert calls == ["hello"]
        else:
            with pytest.raises(WriteDenied):
                await agent.run("Call echo", deps=runtime)
            assert calls == []
        target = f"/api/settings/chat-mcp/{service.id}"
        assert (
            await client.put(target, json={**body, "enabled": False})
        ).status_code == 200
        assert (await client.delete(target)).status_code == 204
        assert (await client.get("/api/settings/chat-mcp")).json() == []


async def test_unavailable_service_has_no_tools(monkeypatch):
    @asynccontextmanager
    async def offline(_service):
        raise ConnectionError("offline")
        yield

    monkeypatch.setattr(chat_mcp, "connect", offline)
    service = chat_mcp.Service(
        id="abcdef123456",
        name="Offline",
        url="https://test.example/mcp",
        tools=["echo"],
        enabled=True,
    )
    async with chat_mcp.ChatMcpToolset(service) as toolset:
        assert await toolset.get_tools(None) == {}
