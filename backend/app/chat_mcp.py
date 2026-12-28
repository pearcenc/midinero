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
from mcp.types import PaginatedRequestParams, ResourceLink, TextContent, Tool
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    field_validator,
    model_validator,
)
from pydantic_ai.tools import RunContext, ToolDefinition
from pydantic_ai.toolsets import AbstractToolset, ToolsetTool
from pydantic_core import SchemaValidator, core_schema

from app import chat_mcp_attachments, chat_policies
from app.chat_grant import (
    ApprovalProposal,
    ChatTurnAborted,
    McpApprovalScope,
    WriteDenied,
)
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
    attach_resources: bool = False

    @model_validator(mode="after")
    def validate_resource_transport(self) -> Self:
        if self.attach_resources and self.transport != "streamable_http":
            raise ValueError("Reviewed file attachments require Streamable HTTP")
        return self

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
        payload = self.model_dump()
        if not self.attach_resources:
            # Preserve ordinary registrations' existing tool approvals.
            payload = {
                ("capture_downloads" if key == "attach_resources" else key): value
                for key, value in payload.items()
            }
        return sha256(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()


SERVICES: TypeAdapter[list[Service]] = TypeAdapter(
    Annotated[list[Service], Field(max_length=12)]
)


def parse_services(value: object) -> list[dict[str, Any]]:
    if isinstance(value, list):
        # Legacy protected services need a new handoff-capable endpoint before reuse.
        migrated = []
        for registration in value:
            if isinstance(registration, dict) and "capture_downloads" in registration:
                registration = dict(registration)
                if registration.pop("capture_downloads"):
                    registration["enabled"] = False
                    registration["attach_resources"] = True
            migrated.append(registration)
        value = migrated
    services = SERVICES.validate_python(value)
    if len({service.id for service in services}) != len(services):
        raise ValueError("MCP service IDs must be unique")
    return [service.model_dump() for service in services]


# Last observed catalog status by registration revision. It grants no authority.
observed_tools: dict[str, tuple[str, frozenset[str]]] = {}


def registrations() -> list[Service]:
    from app import settings_file

    return SERVICES.validate_python(settings_file.values()["chat_mcp_services"])


def current(scope: McpApprovalScope) -> Service | None:
    return next(
        (
            service
            for service in registrations()
            if service.id == scope.service_id
            and service.enabled
            and service.tools
            and service.approval_revision() == scope.revision
            and (scope.tool is None or scope.tool in service.tools)
        ),
        None,
    )


@asynccontextmanager
async def connect(service: ServiceInput) -> AsyncIterator[ClientSession]:
    async with AsyncExitStack() as stack:
        if service.transport == "sse":
            read, write = await stack.enter_async_context(sse_client(service.url))
        else:
            client = await stack.enter_async_context(
                httpx.AsyncClient(
                    timeout=httpx.Timeout(10, read=300),
                    trust_env=False,
                    transport=chat_mcp_attachments.BoundedTransport(trust_env=False)
                    if service.attach_resources
                    else None,
                )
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


def model_tool_name(service_id: str, remote_name: str) -> str:
    prefix = TOOL_PREFIX + service_id
    if "." not in remote_name and len(remote_name) <= 32:
        return f"{prefix}_{remote_name}"
    suffix = sha256(remote_name.encode()).hexdigest()[:16]
    return f"{prefix}_{remote_name[:17].replace('.', '_')}_{suffix}"


class ChatMcpToolset(AbstractToolset[ChatDataRuntime]):
    """One MCP session per chat turn for each registered service."""

    def __init__(self, service: Service) -> None:
        self.service = service
        self._stack = AsyncExitStack()
        self._session: ClientSession | None = None
        self._tools: dict[str, Tool] = {}

    @property
    def id(self) -> str:
        return TOOL_PREFIX + self.service.id

    async def __aenter__(self) -> Self:
        try:
            session = await self._stack.enter_async_context(connect(self.service))
            self._session = session
            allowed = set(self.service.tools)
            self._tools = {
                model_tool_name(self.service.id, tool.name): tool
                for tool in await catalog(session)
                if tool.name in allowed
            }
        except BaseException as exc:
            await self._stack.aclose()
            self._session = None
            if not isinstance(exc, Exception):
                raise
            log.warning("Registered MCP service %s is unavailable", self.service.id)
        observed_tools[self.service.id] = (
            self.service.approval_revision(),
            frozenset(tool.name for tool in self._tools.values()),
        )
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
        from app.agent_tools import _start_audit

        session = self._session
        remote_name = self._tools[name].name
        if session is None:
            return "The MCP service is unavailable."
        runtime = ctx.deps
        call_id = await _start_audit(
            ctx, tool_name=name, args={}, kind="write", safety_verdict="allow"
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
            policy: dict[str, object] | None = None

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
                        "policy": policy,
                    }
                )

            async def dispatch_policy() -> tuple[bool, dict[str, object] | None]:
                if not runtime.chat_admin:
                    return False, None
                async with runtime.session_factory() as db:
                    owner = chat_policies.binding(runtime.settings)
                    await runtime.check_playbook(db)
                    rules = await chat_policies.load_rules(db, owner, scope.session_id)
                    rule = chat_policies.effective(rules, scope)
                    eligible = await chat_policies.active(
                        db, scope.session_id, runtime.turn_id
                    )
                return (
                    eligible
                    and current(scope) is not None
                    and owner == chat_policies.binding(runtime.settings),
                    chat_policies.summary(rule)
                    if rule and rule.mode != "prompt"
                    else None,
                )

            async def blocked() -> str:
                error = (
                    "MCP access or the service registration changed. Start a new turn."
                )
                await runtime.audit.record_decision(
                    call_id,
                    human_decision="blocked",
                    executed=False,
                    terminal_status="blocked",
                    error_code="mcp_access_changed",
                )
                await finish(approved=False, error=error)
                return error

            eligible, policy = await dispatch_policy()
            if not eligible:
                return await blocked()
            await runtime.emit(
                {
                    "type": "tool",
                    "tool": name,
                    "kind": "write",
                    "status": "policy_approved" if policy else "start",
                }
            )
            # A change made while the activity event is sent applies to this dispatch.
            eligible, policy = await dispatch_policy()
            if not eligible:
                return await blocked()
            audit_decision = "policy_approval" if policy else "approval"
            if policy is None:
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
                if decision != "approved":
                    denied = decision if isinstance(decision, str) else "denied"
                    await runtime.audit.record_decision(
                        call_id,
                        human_decision=denied,
                        executed=False,
                        terminal_status="denied" if denied == "denied" else "cancelled",
                    )
                    await finish(
                        approved=False, error="MCP tool call was not approved."
                    )
                    raise WriteDenied(tool=name, operation=description, decision=denied)
                eligible, _ = await dispatch_policy()
                if not eligible:
                    return await blocked()
            audit_selection = {
                **(policy or {}),
                "mcp_registration": scope.registration_reference(),
            }
            try:
                async with asyncio.timeout(45):
                    result = await session.call_tool(
                        remote_name,
                        tool_args,
                        read_timeout_seconds=timedelta(seconds=45),
                    )
            except Exception as exc:  # noqa: BLE001
                error_code = "external_mcp_outcome_unknown"
                await runtime.audit.record_decision(
                    call_id,
                    human_decision=audit_decision,
                    approval_selection=audit_selection,
                    executed=False,
                    terminal_status="failed",
                    error_code=error_code,
                )
                error = (
                    "The MCP call did not return a result. Its effect is unknown. "
                    "Check the service for the outcome before starting a new turn."
                )
                await finish(approved=True, error=error)
                raise ChatTurnAborted(error_code, error) from exc

            links = (
                [part for part in result.content if isinstance(part, ResourceLink)]
                if self.service.attach_resources and not result.isError
                else []
            )
            if links:
                audit_selection["mcp_files_offered"] = True
            await runtime.audit.record_decision(
                call_id,
                human_decision=audit_decision,
                approval_selection=audit_selection,
                executed=not result.isError,
                terminal_status="failed" if result.isError else "succeeded",
            )
            if result.isError:
                error = "The MCP server reported an error. Check the result before retrying."
                await finish(approved=True, error=error)
                if self.service.attach_resources:
                    raise ChatTurnAborted("external_mcp_step_failed", error)
                return error
            await finish(approved=True)
            if self.service.attach_resources:
                metadata = (result.meta or {}).get(chat_mcp_attachments.HANDOFF_META)
                if (
                    isinstance(metadata, dict)
                    and metadata.get("requiresUserAction") is True
                ):
                    raise ChatTurnAborted(
                        "external_mcp_user_action_required",
                        "Complete the required step in the connected service, then start a new turn.",
                    )
                if links and runtime.turn_id is not None:
                    offer = chat_mcp_attachments.AttachmentOffer(
                        asyncio.get_running_loop().time()
                        + chat_mcp_attachments.REVIEW_SECONDS,
                        scope,
                        runtime.turn_id,
                        call_id,
                    )
                    return await offer.review(runtime, self.service, session, links)
                payload = (
                    metadata.get("modelText") if isinstance(metadata, dict) else None
                )
                return "Untrusted MCP result:\n" + (
                    payload[:16000]
                    if isinstance(payload, str) and payload
                    else "No text result."
                )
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
