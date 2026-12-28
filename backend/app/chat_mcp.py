"""Registered external MCP services and their chat toolsets."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from hashlib import sha256
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import PaginatedRequestParams, TextContent, Tool
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    field_validator,
)
from pydantic_ai.tools import RunContext, ToolDefinition
from pydantic_ai.toolsets import AbstractToolset, ToolsetTool
from pydantic_core import SchemaValidator, core_schema

from app.chat_grant import ApprovalProposal, Decision, McpApprovalScope, WriteDenied
from app.tool_runtime import ChatDataRuntime

log = logging.getLogger(__name__)
TOOL_PREFIX = "external_mcp_"
_MCP_NAME = r"^[a-zA-Z0-9_.-]{1,128}$"
ToolName = Annotated[str, StringConstraints(pattern=_MCP_NAME)]
ServiceId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{12}$")]
_ARGUMENTS = SchemaValidator(
    core_schema.dict_schema(core_schema.str_schema(), core_schema.any_schema())
)


class ServiceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=1, max_length=2048)
    transport: Literal["streamable_http", "sse"] = "streamable_http"
    tools: list[ToolName] = Field(default_factory=list, max_length=40)
    enabled: bool = False

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        if any(character.isspace() or ord(character) < 32 for character in value):
            raise ValueError("Enter an HTTP or HTTPS endpoint without credentials")
        try:
            url = urlsplit(value)
            if (
                url.scheme not in {"http", "https"}
                or not url.hostname
                or url.username is not None
                or url.password is not None
                or url.query
                or url.fragment
                or "\\" in value
                or url.port == 0
            ):
                raise ValueError
            httpx.URL(value)
        except ValueError, httpx.InvalidURL:
            raise ValueError(
                "Enter an HTTP or HTTPS endpoint without credentials"
            ) from None
        return value

    @field_validator("tools")
    @classmethod
    def unique_tools(cls, tools: list[str]) -> list[str]:
        return list(dict.fromkeys(tools))


class Service(ServiceInput):
    id: ServiceId
    revision: str = ""

    def approval_revision(self) -> str:
        return sha256(self.model_dump_json().encode()).hexdigest()


SERVICES: TypeAdapter[list[Service]] = TypeAdapter(
    Annotated[list[Service], Field(max_length=12)]
)


def parse_services(value: object) -> list[dict[str, Any]]:
    services = SERVICES.validate_python(value)
    if len({service.id for service in services}) != len(services):
        raise ValueError("MCP service IDs must be unique")
    return [service.model_dump() for service in services]


@asynccontextmanager
async def connect(service: ServiceInput) -> AsyncIterator[ClientSession]:
    async with AsyncExitStack() as stack:
        if service.transport == "sse":
            read, write = await stack.enter_async_context(sse_client(service.url))
        else:
            client = await stack.enter_async_context(
                httpx.AsyncClient(timeout=httpx.Timeout(10, read=300), trust_env=False)
            )
            read, write, _ = await stack.enter_async_context(
                streamable_http_client(service.url, http_client=client)
            )
        session = await stack.enter_async_context(
            ClientSession(read, write, read_timeout_seconds=timedelta(seconds=10))
        )
        await session.initialize()
        yield session


async def catalog(session: ClientSession) -> list[Tool]:
    tools: list[Tool] = []
    cursor = None
    for _ in range(8):
        page = await session.list_tools(params=PaginatedRequestParams(cursor=cursor))
        tools.extend(
            tool
            for tool in page.tools
            if re.fullmatch(_MCP_NAME, tool.name)
            and tool.inputSchema.get("type") == "object"
        )
        cursor = page.nextCursor
        if cursor is None:
            break
    return tools


class ChatMcpToolset(AbstractToolset[ChatDataRuntime]):
    """One MCP session per chat turn, retaining the server's browser state."""

    def __init__(self, service: Service) -> None:
        self.service = service
        self._stack = AsyncExitStack()
        self._session: ClientSession | None = None
        self._tools: dict[str, Tool] = {}

    @property
    def id(self) -> str:
        return TOOL_PREFIX + self.service.id

    def _tool_name(self, remote_name: str) -> str:
        if "." not in remote_name and len(remote_name) <= 32:
            return f"{self.id}_{remote_name}"
        suffix = sha256(remote_name.encode()).hexdigest()[:16]
        return f"{self.id}_{remote_name[:17].replace('.', '_')}_{suffix}"

    async def __aenter__(self) -> Self:
        try:
            session = await self._stack.enter_async_context(connect(self.service))
            self._session = session
            allowed = set(self.service.tools)
            self._tools = {
                self._tool_name(tool.name): tool
                for tool in await catalog(session)
                if tool.name in allowed
            }
        except BaseException as exc:
            await self._stack.aclose()
            self._session = None
            if not isinstance(exc, Exception):
                raise
            log.warning("Registered MCP service %s is unavailable", self.service.id)
        return self

    async def __aexit__(self, *exc: Any) -> None:
        self._session = None
        self._tools.clear()
        await self._stack.__aexit__(*exc)

    async def get_tools(
        self, ctx: RunContext[ChatDataRuntime]
    ) -> dict[str, ToolsetTool[ChatDataRuntime]]:
        return {
            name: ToolsetTool(
                toolset=self,
                tool_def=ToolDefinition(
                    name=name,
                    description=f"{self.service.name}: {remote.description or remote.name}",
                    parameters_json_schema=remote.inputSchema,
                    sequential=True,
                ),
                max_retries=0,
                args_validator=_ARGUMENTS,
            )
            for name, remote in self._tools.items()
        }

    async def call_tool(
        self,
        name: str,
        tool_args: dict[str, Any],
        ctx: RunContext[ChatDataRuntime],
        tool: ToolsetTool[ChatDataRuntime],
    ) -> str:
        from app import settings_file
        from app.agent_tools import _start_audit

        session = self._session
        remote_name = self._tools[name].name
        if session is None:
            return "The MCP service is unavailable."
        runtime = ctx.deps
        call_id = await _start_audit(
            ctx, tool_name=name, args=tool_args, kind="write", safety_verdict="allow"
        )
        description = f"Call {remote_name} on {self.service.name}"
        changes = {
            "columns": ["Service", "Tool", "Arguments"],
            "rows": [
                [
                    self.service.url,
                    remote_name,
                    json.dumps(tool_args, ensure_ascii=False),
                ]
            ],
        }
        async with runtime.write_lock:
            scope = McpApprovalScope(
                runtime.session_id,
                self.service.id,
                self.service.approval_revision(),
                remote_name,
            )
            grant_id: str | None = None

            async def finish(*, approved: bool, error: str | None = None) -> None:
                await runtime.emit(
                    {
                        "type": "tool_result",
                        "tool": name,
                        "kind": "write",
                        "grantId": grant_id,
                        "ok": error is None,
                        "approved": approved,
                        "error": error,
                    }
                )

            automatic = runtime.approvals.mcp_approved(scope)
            await runtime.emit(
                {
                    "type": "tool",
                    "tool": name,
                    "kind": "write",
                    "status": "session_approved" if automatic else "start",
                }
            )
            decision: Decision
            if automatic and runtime.approvals.mcp_approved(scope):
                decision = "approved"
                audit_decision = "session_approval"
            else:
                grant_id = runtime.approvals.new_grant_id()
                runtime.approvals.register(
                    grant_id,
                    ApprovalProposal(
                        grant_id=grant_id,
                        tool=name,
                        description=description,
                        requires_care=True,
                        chat_tool_call_id=call_id,
                        turn_id=runtime.turn_id,
                        changes=changes,
                        mcp_scope=scope,
                    ),
                )
                await runtime.emit(
                    {
                        "type": "approval_request",
                        "grantId": grant_id,
                        "tool": name,
                        "description": description,
                        "changes": changes,
                        "safety_verdict": "allow",
                        "requires_care": True,
                        "mcp_session_id": runtime.session_id,
                        "mcp_tool": remote_name,
                        "mcp_service": {
                            "id": self.service.id,
                            "name": self.service.name,
                        },
                    }
                )
                decision = await runtime.approvals.await_decision(grant_id)
                audit_decision = "approval"
            if decision != "approved":
                denied = decision if isinstance(decision, str) else "denied"
                await runtime.audit.record_decision(
                    call_id,
                    human_decision=denied,
                    executed=False,
                    terminal_status="denied" if denied == "denied" else "cancelled",
                )
                await finish(approved=False, error="MCP tool call was not approved.")
                raise WriteDenied(tool=name, operation=description, decision=denied)
            if (
                self.service.model_dump()
                not in settings_file.values()["chat_mcp_services"]
            ):
                await runtime.audit.record_decision(
                    call_id,
                    human_decision=audit_decision,
                    executed=False,
                    terminal_status="blocked",
                    error_code="mcp_service_changed",
                )
                error = "The MCP service configuration changed. Start a new turn."
                await finish(approved=True, error=error)
                return error
            try:
                async with asyncio.timeout(45):
                    result = await session.call_tool(
                        remote_name,
                        tool_args,
                        read_timeout_seconds=timedelta(seconds=45),
                    )
            except Exception:  # noqa: BLE001
                await runtime.audit.record_decision(
                    call_id,
                    human_decision=audit_decision,
                    executed=False,
                    terminal_status="failed",
                    error_code="external_mcp_outcome_unknown",
                )
                error = (
                    "The MCP call did not return a result. Its effect is unknown. "
                    "Do not retry automatically."
                )
                await finish(approved=True, error=error)
                return error

            await runtime.audit.record_decision(
                call_id,
                human_decision=audit_decision,
                executed=not result.isError,
                terminal_status="failed" if result.isError else "succeeded",
            )
            if result.isError:
                error = "The MCP server reported an error. Check the result before retrying."
                await finish(approved=True, error=error)
                return error
            await finish(approved=True)
            payload = (
                json.dumps(result.structuredContent, ensure_ascii=False)
                if result.structuredContent is not None
                else "\n".join(
                    part.text
                    for part in result.content
                    if isinstance(part, TextContent)
                )
            )
            return "Untrusted MCP result:\n" + (payload[:16000] or "No text result.")
