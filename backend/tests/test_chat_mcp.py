"""Outgoing MCP settings, discovery allowlist, and per-call approval."""

import asyncio
import json
from contextlib import asynccontextmanager
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

import app.repositories as repo
from app import chat_mcp, settings_file
from app.api import chat as chat_api
from app.chat_grant import (
    ApprovalProposal,
    PendingApprovalBroker,
    WriteDenied,
)
from app.config import settings
from app.db import SessionFactory
from app.main import app
from app.models import ChatTurnStatus


@pytest.mark.parametrize("decision", ["approved", "denied", "chat", "tool"])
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

        async with SessionFactory() as db:
            chat = await repo.create_chat_session(
                db, title=None, search_enabled=False, tools_enabled=True
            )
            turn = await repo.create_chat_turn(db, chat.id)
            assert turn is not None
            await db.commit()
            session_id, turn_id = chat.id, turn.id

        approvals_requested = []
        scope_option = (
            "approve_tool_for_chat" if decision == "tool" else "approve_for_chat"
        )

        async def approve(proposal):
            assert proposal.changes["rows"][0][1:] == ["echo", '{"text": "hello"}']
            approvals_requested.append(proposal)
            if decision in {"chat", "tool"}:
                response = await client.post(
                    f"/api/chat/grants/{proposal.grant_id}/approved",
                    json={scope_option: True},
                )
                assert response.status_code == 200
                return "approved"
            return decision

        broker = PendingApprovalBroker(request_decision=approve)
        monkeypatch.setattr(chat_api, "_APPROVALS", broker)
        runtime = SimpleNamespace(
            audit=SimpleNamespace(
                record_start=AsyncMock(return_value=1), record_decision=AsyncMock()
            ),
            approvals=broker,
            session_id=session_id,
            turn_id=turn_id,
            write_lock=asyncio.Lock(),
            emit=AsyncMock(),
            chat_admin=True,
            check_playbook=AsyncMock(),
            settings=settings,
            session_factory=SessionFactory,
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
        if decision != "denied":
            response = await agent.run("Call echo", deps=runtime)
            assert response.output == "done"
            assert calls == ["hello"]
        else:
            with pytest.raises(WriteDenied):
                await agent.run("Call echo", deps=runtime)
            assert calls == []
        assert len(approvals_requested) == 1
        if decision in {"chat", "tool"}:
            policy_url = f"/api/chat/sessions/{session_id}/tool-policies"
            state = (await client.get(policy_url)).json()["services"][0]
            row = state["tools"][0]
            assert row["mode"] == "session"
            assert row["inherited"] == (decision == "chat")
            assert row["direct"] == (decision == "tool")

            async with SessionFactory() as db:
                await repo.finish_chat_turn(db, turn_id, ChatTurnStatus.COMPLETED)
                next_turn = await repo.create_chat_turn(db, session_id)
                assert next_turn is not None
                await db.commit()
                runtime.turn_id = next_turn.id
            await agent.run("Call echo again", deps=runtime)
            assert calls == ["hello", "hello"]
            assert len(approvals_requested) == 1
            assert (
                runtime.audit.record_decision.await_args.kwargs["human_decision"]
                == "policy_approval"
            )

            ordinary_grant = broker.new_grant_id()
            broker.register(
                ordinary_grant,
                ApprovalProposal(
                    grant_id=ordinary_grant,
                    tool="update_label",
                    description="Update a label",
                    turn_id=runtime.turn_id,
                ),
            )
            response = await client.post(
                f"/api/chat/grants/{ordinary_grant}/approved",
                json={scope_option: True},
            )
            assert response.status_code == 422

            revoked = await client.put(
                policy_url,
                json={
                    "service_id": service.id,
                    "revision": service.approval_revision(),
                    "tool": "echo" if decision == "tool" else None,
                    "mode": "prompt",
                },
            )
            assert revoked.status_code == 204
            await agent.run("Call echo after revoke", deps=runtime)
            assert calls == ["hello", "hello", "hello"]
            assert len(approvals_requested) == 2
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


def test_legacy_file_handoff_settings_keep_protected_services_disabled():
    registration = {
        "name": "Fixture",
        "url": "https://test.example/mcp",
        "transport": "streamable_http",
        "tools": ["export"],
        "enabled": True,
        "capture_downloads": False,
        "id": "feed00000000",
        "revision": "fixture",
    }
    ordinary = chat_mcp.Service.model_validate(
        chat_mcp.parse_services([registration])[0]
    )
    legacy_revision = sha256(
        json.dumps(registration, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    assert ordinary.enabled and not ordinary.attach_resources
    assert ordinary.approval_revision() == legacy_revision

    protected = chat_mcp.parse_services([{**registration, "capture_downloads": True}])[
        0
    ]
    assert protected["attach_resources"] is True
    assert protected["enabled"] is False
    assert chat_mcp.parse_services([protected]) == [protected]
