"""Pre-validation capture for lossless agent tool-call auditing."""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.capabilities.abstract import WrapToolExecuteHandler
from pydantic_ai.exceptions import ModelRetry
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.tools import RunContext, ToolDefinition
from pydantic_core import to_jsonable_python

from app import chat_policies
from app.chat_grant import ApprovalProposal, ChatTurnAborted, Decision
from app.tool_runtime import ChatDataRuntime


class ExactToolAuditCapability(AbstractCapability[ChatDataRuntime]):
    """Capture raw call arguments before Pydantic adds defaults or rejects them."""

    async def before_tool_validate(
        self,
        ctx: RunContext[ChatDataRuntime],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: str | dict[str, Any],
    ) -> str | dict[str, Any]:
        from app.agent_tools import WRITE_TOOL_NAMES
        from app.chat_mcp import TOOL_PREFIX
        from app.report_tools import REPORT_TOOL_NAMES

        del call
        external = tool_def.name.startswith(TOOL_PREFIX)
        ctx.deps.audit.capture_raw_args(ctx.tool_call_id, {} if external else args)
        submitted = ctx.deps.audit.consume_raw_args(ctx.tool_call_id, {})
        # Re-capture so the tool body can associate this durable row with the
        # same call while keeping the immutable raw mapping.
        ctx.deps.audit.capture_raw_args(ctx.tool_call_id, submitted)
        kind = (
            "report"
            if tool_def.name in REPORT_TOOL_NAMES
            else "write"
            if tool_def.name in WRITE_TOOL_NAMES or external
            else "read"
        )
        call_id = await ctx.deps.audit.record_start(
            tool_name=tool_def.name,
            args=submitted,
            kind=kind,
            safety_verdict="pending" if kind == "write" else "allow",
        )
        ctx.deps.audit.capture_started_call(ctx.tool_call_id, call_id)
        return args

    async def before_tool_execute(
        self,
        ctx: RunContext[ChatDataRuntime],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        await ctx.deps.check_playbook()
        return args

    async def wrap_tool_execute(
        self,
        ctx: RunContext[ChatDataRuntime],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        handler: WrapToolExecuteHandler,
    ) -> Any:
        from app.agent_tools import (
            DATA_TOOL_ALLOWLIST,
            PROTECTED_WRITE_TOOL_NAMES,
            _activity_args,
        )

        runtime = ctx.deps
        tool = tool_def.name
        if (
            not runtime.chat_admin
            or runtime.mcp
            or tool not in DATA_TOOL_ALLOWLIST
            or tool in PROTECTED_WRITE_TOOL_NAMES
        ):
            return await handler(args)

        async with runtime.session_factory() as session:
            rule = await chat_policies.builtin_rule(
                session, runtime.settings, runtime.session_id, tool
            )
        if rule is None:
            return await handler(args)
        call_id = runtime.audit.consume_started_call(ctx.tool_call_id)
        if call_id is not None:
            runtime.audit.capture_started_call(ctx.tool_call_id, call_id)
        policy = chat_policies.summary(rule)
        if rule.mode == "prompt":
            async with runtime.write_lock:
                decision = await self._approve_builtin_call(
                    runtime, tool, _activity_args(tool, args)
                )
            if decision != "approved":
                if call_id is not None:
                    await runtime.audit.record_decision(
                        call_id,
                        human_decision=decision
                        if isinstance(decision, str)
                        else "none",
                        executed=False,
                        terminal_status="blocked",
                        approval_selection=policy,
                    )
                raise ChatTurnAborted(
                    "builtin_call_not_approved", f"{tool} was not approved."
                )
        async with runtime.session_factory() as session:
            await runtime.check_playbook(session)
            if not await chat_policies.active(
                session, runtime.session_id, runtime.turn_id
            ):
                raise ChatTurnAborted(
                    "builtin_policy_changed", "Data access changed. Start a new turn."
                )
        result = await handler(args)
        if call_id is not None:
            await runtime.audit.record_decision(
                call_id,
                human_decision="approval"
                if rule.mode == "prompt"
                else "policy_approval",
                executed=False,
                approval_selection=policy,
            )
        return result

    @staticmethod
    async def _approve_builtin_call(
        runtime: ChatDataRuntime, tool: str, args: dict[str, Any]
    ) -> Decision:
        grant_id = runtime.approvals.new_grant_id()
        description = f"Call {tool}"
        changes = {
            "columns": ["Tool", "Arguments"],
            "rows": [[tool, json.dumps(to_jsonable_python(args), ensure_ascii=False)]],
        }
        runtime.approvals.register(
            grant_id,
            ApprovalProposal(
                grant_id=grant_id,
                tool=tool,
                description=description,
                turn_id=runtime.turn_id,
                changes=changes,
            ),
        )
        try:
            await runtime.emit(
                {
                    "type": "approval_request",
                    "grantId": grant_id,
                    "tool": tool,
                    "description": description,
                    "changes": changes,
                    "safety_verdict": "allow",
                }
            )
            decision = await runtime.approvals.await_decision(grant_id)
        finally:
            runtime.approvals.discard(grant_id)
        if decision != "approved":
            await runtime.emit(
                {
                    "type": "tool_result",
                    "tool": tool,
                    "kind": "write",
                    "grantId": grant_id,
                    "ok": False,
                    "approved": False,
                }
            )
        return decision

    async def on_tool_validate_error(
        self,
        ctx: RunContext[ChatDataRuntime],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: str | dict[str, Any],
        error: ValidationError | ModelRetry,
    ) -> dict[str, Any]:
        del call, args
        del tool_def
        ctx.deps.audit.consume_raw_args(ctx.tool_call_id, {})
        call_id = ctx.deps.audit.consume_started_call(ctx.tool_call_id)
        if call_id is None:  # defensive: hook ordering must not lose an attempt
            raise RuntimeError("tool audit start was not captured") from error
        await ctx.deps.audit.record_outcome(
            call_id,
            terminal_status="invalid",
            error_code=type(error).__name__,
        )
        raise error
