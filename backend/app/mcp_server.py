"""Container Streamable HTTP transport for the shared data toolbox (#0480)."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from anyio import CancelScope
from mcp import types
from mcp.server import Server
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.session import ServerSession
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.shared.context import RequestContext
from mcp.shared.exceptions import McpError
from pydantic import BaseModel, ValidationError
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.toolsets import FunctionToolset
from pydantic_ai.usage import RunUsage
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from app import repositories as repo
from app import runtime_settings, sandbox, settings_file
from app.agent_tools import (
    DATA_TOOL_ALLOWLIST,
    PROTECTED_WRITE_TOOL_NAMES,
    register_data_tools,
)
from app.authz import request_identity
from app.chat_grant import ApprovalProposal, PendingApprovalBroker, WriteDenied
from app.config import Settings
from app.db import SessionFactory
from app.models import ChatSession
from app.sql_query import financial_query_available
from app.tool_runtime import (
    AuditWriter,
    ChatDataRuntime,
    Frame,
    Outbox,
    build_data_runtime,
)

APPROVAL_TIMEOUT_SECONDS = 120
TOKEN_PATTERN = re.compile(rb"[A-Za-z0-9._~+/-]{32,512}={0,2}")


class McpSession:
    def __init__(self) -> None:
        self.call_lock = asyncio.Lock()
        self.owner: ChatSession | None = None

    async def audit_owner(self) -> ChatSession:
        if self.owner is None:
            async with SessionFactory() as session:
                owner = await repo.create_chat_session(
                    session, title=None, search_enabled=False, mcp=True
                )
                await session.commit()
                self.owner = owner
        return self.owner


class ToolOutbox(Outbox):
    """Keep the terminal status for MCP without a chat SSE consumer."""

    failed = False

    async def put(self, frame: Frame) -> None:
        if frame.get("type") == "tool_result":
            self.failed = frame.get("ok") is False


def _no_model(*_: object) -> Any:
    raise RuntimeError("MCP invokes the tool directly")


DIRECT_TOOL_MODEL = FunctionModel(_no_model)


def _result(message: str, *, error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=message)], isError=error
    )


def _writes_allowed(request: Request) -> bool:
    identity = request_identity(request)
    # The MCP bearer grants tool access independently of the anonymous UI role.
    return not identity.asserted or identity.can_write


async def _catalog(
    settings: Settings, *, write_tools: bool
) -> tuple[FunctionToolset[ChatDataRuntime], sandbox.SandboxBackend]:
    async with SessionFactory() as session:
        sql = (
            await repo.get_application_settings(session)
        ).query_financial_data_enabled
    backend = sandbox.effective_backend(
        settings_file.values()["sandbox_backend"], settings
    )
    toolset: FunctionToolset[ChatDataRuntime] = FunctionToolset()
    register_data_tools(
        toolset,
        sandbox_backend=backend,
        query_financial_data_enabled=sql and await financial_query_available(settings),
        write_tools_enabled=write_tools,
        chat_context=False,
    )
    if not toolset.tools.keys() <= DATA_TOOL_ALLOWLIST or (
        not write_tools and toolset.tools.keys() & PROTECTED_WRITE_TOOL_NAMES
    ):
        raise RuntimeError("MCP tool registration violated the shared allowlist")
    return toolset, backend


async def _confirm(
    context: RequestContext[ServerSession, McpSession, Request],
    proposal: ApprovalProposal,
    arguments: dict[str, Any],
) -> str:
    params = context.session.client_params
    capabilities = params.capabilities.elicitation if params else None
    if capabilities is None or (
        capabilities.form is None and capabilities.url is not None
    ):
        return "elicitation_unavailable"
    changes = {
        key: value
        for key, value in (proposal.changes or {}).items()
        if key != "selectionIds"
    }
    message = (
        f"Confirm the entire Midinero change ({proposal.tool}).\n"
        f"{proposal.description}\n"
        f"Safety assessment: {proposal.safety_verdict}\n"
        f"Changes: {json.dumps(changes, ensure_ascii=False)}\n"
        f"Submitted arguments: {json.dumps(arguments, ensure_ascii=False)}"
    )
    try:
        async with asyncio.timeout(APPROVAL_TIMEOUT_SECONDS):
            response = await context.session.elicit_form(
                message,
                {"type": "object", "properties": {}},
                related_request_id=context.request_id,
            )
    except TimeoutError:
        return "timeout"
    except McpError, ValidationError:
        return "elicitation_failed"
    if response.action == "accept":
        return "approved" if not response.content else "elicitation_failed"
    return "denied" if response.action == "decline" else "cancelled"


class McpEndpoint:
    def __init__(self, settings: Settings, token: bytes) -> None:
        self._settings = settings
        self._token = token
        self._manager: StreamableHTTPSessionManager | None = None

    @asynccontextmanager
    async def run(self) -> AsyncIterator[None]:
        manager = StreamableHTTPSessionManager(self._server(), max_sessions=16)
        async with manager.run():
            self._manager = manager
            try:
                yield
            finally:
                self._manager = None

    @asynccontextmanager
    async def _session(
        self, _: Server[McpSession, Request]
    ) -> AsyncIterator[McpSession]:
        context = McpSession()
        try:
            yield context
        finally:
            if context.owner is not None:
                with CancelScope(shield=True):
                    await asyncio.to_thread(
                        sandbox.delete_session_folder,
                        self._settings,
                        context.owner.uid,
                        mcp=True,
                    )

    def _server(self) -> Server[McpSession, Request]:
        server: Server[McpSession, Request] = Server("midinero", lifespan=self._session)

        async def list_tools() -> list[types.Tool]:
            request = server.request_context.request
            assert request is not None
            await runtime_settings.refresh()
            catalog, _ = await _catalog(
                self._settings, write_tools=_writes_allowed(request)
            )
            return [
                types.Tool(
                    name=tool.name,
                    description=tool.description,
                    inputSchema=tool.function_schema.json_schema,
                )
                for tool in catalog.tools.values()
            ]

        async def call_tool(
            name: str, arguments: dict[str, Any]
        ) -> types.CallToolResult:
            context = server.request_context
            request = context.request
            assert request is not None
            state = context.lifespan_context
            async with state.call_lock:
                await runtime_settings.refresh()
                catalog, backend = await _catalog(
                    self._settings, write_tools=_writes_allowed(request)
                )
                if name not in catalog.tools:
                    return _result(
                        "Tool is unavailable in this MCP session.", error=True
                    )
                owner = await state.audit_owner()

                async def confirm(proposal: ApprovalProposal) -> str:
                    return await _confirm(context, proposal, arguments)

                return await self._call(
                    catalog, backend, owner, name, arguments, confirm
                )

        server.list_tools()(list_tools)  # type: ignore[no-untyped-call]
        server.call_tool(validate_input=False)(call_tool)
        return server

    async def _call(
        self,
        catalog: FunctionToolset[ChatDataRuntime],
        backend: sandbox.SandboxBackend,
        owner: ChatSession,
        name: str,
        arguments: dict[str, Any],
        confirm: Callable[[ApprovalProposal], Awaitable[str]],
    ) -> types.CallToolResult:
        audit = AuditWriter(session_factory=SessionFactory, session_id=owner.id)
        outbox = ToolOutbox()
        runtime = build_data_runtime(
            owner,
            settings_=self._settings,
            outbox=outbox,
            approvals=PendingApprovalBroker(request_decision=confirm),
            audit=audit,
            sandbox_backend=backend,
            mcp=True,
        )
        ctx = RunContext(
            deps=runtime,
            model=DIRECT_TOOL_MODEL,
            usage=RunUsage(),
            tool_name=name,
            tool_call_id="mcp",
        )
        tool = (await catalog.get_tools(ctx))[name]
        # The same schema validator and custom validator used by Pydantic AI.
        audit.capture_raw_args(ctx.tool_call_id, arguments)
        try:
            validated = tool.args_validator.validate_python(arguments)
            if tool.args_validator_func is not None:
                result = tool.args_validator_func(ctx, **validated)
                if inspect.isawaitable(result):
                    await result
        except (ValidationError, ModelRetry) as exc:
            call_id = await audit.record_start(
                tool_name=name,
                args=arguments,
                kind="write" if name in PROTECTED_WRITE_TOOL_NAMES else "read",
                safety_verdict="not_assessed",
            )
            await audit.record_outcome(
                call_id, terminal_status="blocked", error_code="validation_error"
            )
            detail = (
                exc.errors(
                    include_input=False, include_context=False, include_url=False
                )
                if isinstance(exc, ValidationError)
                else str(exc)
            )
            return _result(f"Invalid tool arguments: {detail}", error=True)
        try:
            value = await catalog.call_tool(name, validated, ctx, tool)
        except WriteDenied as exc:
            if exc.decision == "elicitation_unavailable":
                return _result(
                    "Use an MCP client that supports form elicitation to confirm this write.",
                    error=True,
                )
            if exc.decision == "elicitation_failed":
                return _result(
                    "MCP confirmation failed. No write was performed.", error=True
                )
            return _result(
                f"Write confirmation {exc.decision}. No write was performed.",
                error=True,
            )
        if isinstance(value, BaseModel):
            value = value.model_dump(mode="json")
        if isinstance(value, dict):
            return types.CallToolResult(
                content=[
                    types.TextContent(
                        type="text", text=json.dumps(value, ensure_ascii=False)
                    )
                ],
                structuredContent=value,
                isError=outbox.failed,
            )
        return _result(str(value), error=outbox.failed)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope)
        # Native clients omit Origin. This endpoint does not accept browser origins.
        if "origin" in headers:
            await JSONResponse({"detail": "Origin forbidden"}, status_code=403)(
                scope, receive, send
            )
            return
        supplied = headers.getlist("authorization")
        scheme, _, token = (
            supplied[0].partition(" ") if len(supplied) == 1 else ("", "", "")
        )
        if scheme.lower() != "bearer" or not secrets.compare_digest(
            token.encode("latin-1"), self._token
        ):
            await JSONResponse(
                {"detail": "MCP bearer credential required"},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="midinero-mcp"'},
            )(scope, receive, send)
            return
        # Bind the SDK session to the effective permission on every HTTP message,
        # including elicitation replies. Do not pass the shared secret into the SDK.
        request = Request(scope)
        capability = "write" if _writes_allowed(request) else "read"
        scope["user"] = AuthenticatedUser(
            AccessToken(
                token="", client_id="midinero-mcp", scopes=[], subject=capability
            )
        )
        assert self._manager is not None
        await self._manager.handle_request(scope, receive, send)


def container_endpoint(settings: Settings) -> McpEndpoint | None:
    if (
        os.environ.get("MIDINERO_CONTAINER") != "1"
        or os.environ.get("MIDINERO_DESKTOP") == "1"
        or not settings.mcp_enabled
    ):
        return None
    try:
        token = Path(settings.mcp_token_file).read_bytes().strip()
    except OSError:
        raise RuntimeError("MCP requires a readable MIDINERO_MCP_TOKEN_FILE") from None
    if not TOKEN_PATTERN.fullmatch(token):
        raise RuntimeError(
            "MCP requires a valid bearer token of at least 32 characters"
        )
    return McpEndpoint(settings, token)
