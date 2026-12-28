"""Pre-validation capture for lossless agent tool-call auditing."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import ModelRetry
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.tools import RunContext, ToolDefinition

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
