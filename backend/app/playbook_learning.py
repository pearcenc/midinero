"""Create bounded proposals from verified chat activity, never raw tool output."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import chat_mcp, playbook_store
from app import repositories as repo
from app.chat_grant import McpApprovalScope
from app.chat_mcp_attachments import ATTACH_TOOL
from app.models import (
    ChatMessage,
    ChatRole,
    ChatToolCall,
    ChatTurn,
    ChatTurnStatus,
    PlaybookDraft,
)
from app.playbook_content import PlaybookContent, Reference, ToolReference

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


@dataclass(frozen=True)
class SourceEvidence:
    ready: bool
    status: str
    tools: tuple[str, ...] = ()
    references: tuple[ToolReference, ...] = ()
    file_handoff: bool = False

    def summary(self) -> dict[str, object]:
        summary: dict[str, object] = {"ready": self.ready, "status": self.status}
        if self.ready:
            summary["checks"] = len(self.tools)
        return summary


async def evidence(db: AsyncSession, chat_id: int, turn_id: int) -> SourceEvidence:
    turn = await db.get(ChatTurn, turn_id)
    if (
        turn is None
        or turn.session_id != chat_id
        or turn.status != ChatTurnStatus.COMPLETED
    ):
        return SourceEvidence(False, "The source turn did not complete.")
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
        return SourceEvidence(
            False, "The source task did not produce a complete result."
        )
    calls = await db.execute(
        select(
            ChatToolCall.id,
            ChatToolCall.tool_name,
            ChatToolCall.terminal_status,
            ChatToolCall.approval_selection,
        )
        .where(ChatToolCall.turn_id == turn_id, ChatToolCall.session_id == chat_id)
        .order_by(ChatToolCall.id)
        .limit(100)
    )
    tools: dict[str, None] = {}
    references: dict[tuple[str, str, str], ToolReference] = {}
    offers: dict[int, ToolReference] = {}
    attached: dict[int, ToolReference] = {}
    for call_id, name, status, selection in calls:
        if status not in {"succeeded", "reused"}:
            return SourceEvidence(
                False, "A required outcome was missing or a tool step failed."
            )
        if status != "succeeded":
            continue
        if name in _READ_STEPS:
            tools[name] = None
            continue
        if not (name.startswith(chat_mcp.TOOL_PREFIX) or name == ATTACH_TOOL):
            continue
        selection = selection or {}
        try:
            reference = ToolReference.model_validate(selection.get("mcp_registration"))
        except ValidationError:
            return SourceEvidence(
                False,
                "The source MCP registration was not recorded. Run the task again before reviewing.",
            )
        key = (reference.service_id, reference.revision, reference.tool)
        tools[name] = None
        if name == ATTACH_TOOL:
            source_call_id = selection.get("mcp_source_call_id")
            if type(source_call_id) is not int:
                return SourceEvidence(
                    False, "The file attachment has no verified source call."
                )
            attached[source_call_id] = reference
        else:
            references[key] = reference
            if selection.get("mcp_files_offered") is True:
                offers[call_id] = reference

    if not tools:
        return SourceEvidence(
            False, "A required outcome was missing or a tool step failed."
        )
    recorded_references = tuple(references.values())
    if offers != attached:
        return SourceEvidence(
            False,
            "The file handoff did not produce a reviewed attachment.",
            references=recorded_references,
        )
    if any(
        chat_mcp.current(
            McpApprovalScope(chat_id, ref.service_id, ref.revision, ref.tool)
        )
        is None
        for ref in recorded_references
    ):
        return SourceEvidence(
            False,
            "A source MCP registration changed or is unavailable. Run the task on the current registration before reviewing.",
            references=recorded_references,
        )
    return SourceEvidence(
        True,
        "Tool outcomes are ready for your verification.",
        tuple(tools),
        recorded_references,
        bool(attached),
    )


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
    verified = await evidence(db, chat_id, turn.id)
    result = verified.summary()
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
        refs: list[Reference] = [*verified.references[:8]]
        steps = [_READ_STEPS[name] for name in verified.tools if name in _READ_STEPS]
        if verified.file_handoff:
            steps.extend(
                [
                    "Confirm the requested scope and use the configured service to produce the file.",
                    "Review the offered file before attaching it. Review any import separately.",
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
            references=refs,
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
    return (await evidence(db, chat_id, turn_id)).ready


def recalled_from_activity(message: ChatMessage) -> tuple[UUID, int] | None:
    for item in message.activity or []:
        if item.get("type") == "playbook_recalled":
            return UUID(str(item["playbook_id"])), int(str(item["revision"]))
    return None
