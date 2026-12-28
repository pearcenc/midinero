"""Create bounded proposals from verified chat activity, never raw tool output."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import chat_capture, chat_mcp, playbook_store
from app import repositories as repo
from app.models import (
    ChatMessage,
    ChatRole,
    ChatToolCall,
    ChatTurn,
    ChatTurnStatus,
    PlaybookDraft,
)
from app.playbook_content import PlaybookContent, Reference, ToolReference

READS = frozenset(
    {
        "get_account",
        "list_accounts",
        "list_labels",
        "list_recurring",
        "query_financial_data",
        "read_budget",
        "read_forecast",
    }
)

# Fixed descriptions prevent raw data, secrets, tool arguments and prior answers from becoming memory.
_READ_STEPS = {
    "get_account": "Read the account balance and recent transactions for the requested period.",
    "list_accounts": "Identify the account in the current database.",
    "list_labels": "Read the available labels before comparing financial records.",
    "list_recurring": "Read the recurring entries relevant to the task.",
    "query_financial_data": "Query the relevant transactions and balances for the requested period.",
    "read_budget": "Read the budget for the requested period.",
    "read_forecast": "Read the cash forecast for the requested period.",
}


async def evidence(
    db: AsyncSession,
    chat_id: int,
    turn_id: int,
) -> tuple[dict[str, object], list[str]]:
    turn = await db.get(ChatTurn, turn_id)
    if (
        turn is None
        or turn.session_id != chat_id
        or turn.status != ChatTurnStatus.COMPLETED
    ):
        return {"ready": False, "status": "The source turn did not complete."}, []
    assistant = await db.scalar(
        select(ChatMessage).where(
            ChatMessage.turn_id == turn_id,
            ChatMessage.session_id == chat_id,
            ChatMessage.role == ChatRole.ASSISTANT,
        )
    )
    if assistant is None or any(
        item.get("type") == "provider_failure" for item in assistant.activity or []
    ):
        return {
            "ready": False,
            "status": "The source task did not produce a complete result.",
        }, []
    calls = await db.execute(
        select(ChatToolCall.tool_name, ChatToolCall.terminal_status)
        .where(ChatToolCall.turn_id == turn_id, ChatToolCall.session_id == chat_id)
        .order_by(ChatToolCall.id)
        .limit(100)
    )
    rows = list(calls)
    seen = list(dict.fromkeys(name for name, status in rows if status == "succeeded"))
    relevant = [
        name
        for name in seen
        if name in READS
        or name == "attach_mcp_resource"
        or name.startswith(chat_mcp.TOOL_PREFIX)
    ]
    failed = any(status not in {"succeeded", "reused"} for _, status in rows)
    if not relevant or failed:
        return {
            "ready": False,
            "status": "A required outcome was missing or a tool step failed.",
        }, []
    if (
        any(name.endswith("_" + chat_capture.CAPTURE_TOOL) for name in seen)
        and "attach_mcp_resource" not in seen
    ):
        return {
            "ready": False,
            "status": "The browser handoff did not produce a reviewed attachment.",
        }, []
    return {
        "ready": True,
        "status": "Tool outcomes are ready for your verification.",
        "checks": len(relevant),
    }, relevant


async def create_draft(
    db: AsyncSession,
    chat_id: int,
    *,
    before_turn: int | None = None,
    target: UUID | None = None,
    source_turn_id: int | None = None,
) -> PlaybookDraft | None:
    if source_turn_id is None:
        query = select(ChatTurn.id).where(ChatTurn.session_id == chat_id)
        if before_turn is not None:
            query = query.where(ChatTurn.id < before_turn)
        source_turn_id = await db.scalar(query.order_by(desc(ChatTurn.id)).limit(1))
    source = await db.scalar(
        select(ChatMessage).where(
            ChatMessage.session_id == chat_id,
            ChatMessage.turn_id == source_turn_id,
            ChatMessage.role == ChatRole.ASSISTANT,
        )
    )
    if source_turn_id is None:
        return None
    turn = await db.get(ChatTurn, source_turn_id)
    if (
        turn is None
        or turn.session_id != chat_id
        or (before_turn is not None and turn.id >= before_turn)
    ):
        return None
    result, tools = await evidence(db, chat_id, turn.id)
    recalled = (
        next(
            (
                item
                for item in (source.activity or [])
                if item.get("type") == "playbook_recalled"
            ),
            None,
        )
        if source and source.turn_id == turn.id
        else None
    )
    if target is None and recalled is not None:
        target = UUID(str(recalled["playbook_id"]))
    if target is not None:
        existing = await playbook_store.current(db, target)
        if existing is None:
            return None
        parent, revision = existing
        body = PlaybookContent.model_validate(revision.body)
        base = parent.revision
        if recalled is not None and (
            parent.archived
            or recalled["revision"] != parent.revision
            or str(target) != recalled["playbook_id"]
        ):
            result = {
                "ready": False,
                "status": "The source used a different or outdated playbook revision.",
            }
    else:
        base = 0
        refs: list[Reference] = []
        refs.extend(
            ToolReference(
                kind="mcp_tool",
                service_id=service.id,
                tool=remote,
                revision=service.approval_revision(),
            )
            for service in chat_mcp.registrations()
            for remote in service.tools
            if service.enabled and chat_mcp.model_tool_name(service.id, remote) in tools
        )
        steps = [_READ_STEPS[name] for name in tools if name in _READ_STEPS]
        if refs:
            steps.extend(
                [
                    "Confirm the browser tab and requested period before choosing an export.",
                    "Start download capture on the selected tab and use the export control.",
                    "Review the captured file before attaching it. Review any import separately.",
                ]
            )
        body = PlaybookContent(
            title="New task playbook",
            scope="Describe the task and the records it applies to.",
            procedure=steps[:10]
            or ["Describe the reusable procedure after verifying the result."],
            success_checks=[
                "Compare the result to the task and verify the selected scope."
            ],
            pause_conditions=[
                "Pause if the account, period, current controls or result are uncertain."
            ],
            references=refs[:8],
        )
    draft = PlaybookDraft(
        session_id=chat_id,
        source_turn_id=turn.id,
        playbook_id=target,
        base_revision=base,
        version=1,
        body=body.model_dump(mode="json"),
        evidence=result,
        expires_at=datetime.now(UTC) + timedelta(minutes=30),
        state="draft",
    )
    db.add(draft)
    await db.flush()
    return draft


async def can_confirm(db: AsyncSession, chat_id: int, turn_id: int) -> bool:
    chat = await repo.get_chat_session(db, chat_id)
    if chat is None or not chat.tools_enabled:
        return False
    result, _ = await evidence(db, chat_id, turn_id)
    return result.get("ready") is True


def recalled_from_activity(message: ChatMessage) -> tuple[UUID, int] | None:
    for item in message.activity or []:
        if item.get("type") == "playbook_recalled":
            return UUID(str(item["playbook_id"])), int(str(item["revision"]))
    return None
