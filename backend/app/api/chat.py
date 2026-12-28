"""AI Chat API — sessions, messages, SSE streaming, and write-grant endpoints.

Session CRUD + message list persist via the shared request-scoped session. The
``POST /sessions/{id}/messages`` endpoint returns a ``text/event-stream`` where
the generator opens its **own dedicated async session** (``SessionFactory()``,
mirroring :func:`app.db.get_session`) to read history and, on ``done``, persist
the assistant message and commit.

Agent **data tools** (when the session opts in via ``tools_enabled``) write
only after a human approval. A write tool pushes an ``approval_request`` frame
onto a shared outbox; the single outbox consumer yields it as SSE while the
model task is suspended awaiting the grant. The two grant endpoints
(``POST /grants/{id}/approved`` / ``/denied``) resolve the in-process grant so
the stream resumes with a ``tool_result`` frame.

All endpoints return 503 with a clear message when the agent cannot be built (no
usable Codex profile — the message says what is missing) — explicit, never
silent (AC.6/AC.11). A session's search toggle never fails a turn: a provider
with no hosted search builds the agent without it, and every session reports
``search_available`` with the reason (#0329).
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Body, Depends, HTTPException, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict
from pydantic_ai.toolsets import FunctionToolset
from sqlalchemy.ext.asyncio import AsyncSession

import app.repositories as repo
from app import (
    chat_mcp,
    chat_policies,
    llm,
    model_catalog,
    playbook_learning,
    playbook_recall,
    runtime_settings,
    sandbox,
    settings_file,
    web_search,
)
from app.agent import build_agent
from app.api.chat_uploads import uploads_out
from app.api.playbooks import draft_out
from app.authz import read_safe, request_identity
from app.chat_attachment_store import captured_attachment
from app.chat_grant import ChatTurnAborted, McpApprovalScope, PendingApprovalBroker
from app.chat_service import (
    ChatRuntime,
    ChatTurnController,
    ensure_session_title,
    run_agent_response,
)
from app.chat_uploads import with_upload_note
from app.config import settings
from app.db import SessionFactory, get_session
from app.identity import RequestIdentity
from app.models import (
    ChatMessage,
    ChatRole,
    ChatSession,
    ChatTurn,
    ChatTurnStatus,
    ChatUpload,
)
from app.playbook_content import learning_requested
from app.schemas import (
    ChatMessageOut,
    ChatMessageSend,
    ChatSessionCreate,
    ChatSessionOut,
    ChatSessionUpdate,
    ChatTurnOut,
    ChatUploadOut,
    WebCitationOut,
)
from app.sql_query import financial_query_available
from app.tool_runtime import AuditWriter, Outbox
from app.tool_runtime import build_data_runtime as _build_data_deps

MAX_MESSAGE_LENGTH = 4000
# "Approve whenever":  write approvals no longer expire, so a single user can
# step away for an hour, come back, and still approve the write — the suspended
# agent turn then continues and the result is persisted even if the SSE
# connection dropped (see the task split in event_stream). Set a number of
# seconds to reintroduce a fail-safe expiry.
GRANT_TIMEOUT_SECONDS: float | None = None

router = APIRouter(prefix="/api/chat", tags=["chat"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdentityDep = Annotated[RequestIdentity, Depends(request_identity)]


# In-process, single-user approval broker shared across a running SSE stream and
# the grant endpoints. Created lazily (needs an event loop); cleared never (a
# resolved grant is removed by await_decision; a never-resolved grant stays until
# the process exits — the accepted tradeoff of "approve whenever").
_APPROVALS: PendingApprovalBroker | None = None


@dataclass
class _LiveTurn:
    controller: ChatTurnController
    agent_task: asyncio.Task[None] | None = None


# This registry is deliberately process-local, matching the in-process
# approval broker. Durable ownership remains in Postgres, so a missing entry
# is safe: the cancel route can still close the durable turn and its audits.
_LIVE_TURNS: dict[int, _LiveTurn] = {}


def _approvals() -> PendingApprovalBroker:
    global _APPROVALS
    if _APPROVALS is None:
        _APPROVALS = PendingApprovalBroker(timeout_seconds=GRANT_TIMEOUT_SECONDS)
    return _APPROVALS


def _require_agent() -> None:
    """Raise 503 with a clear message when the agent cannot be built (AC.6)."""
    if build_agent() is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=llm.not_configured_detail(),
        )


def _session_out(cs: ChatSession, *, message_count: int = 0) -> ChatSessionOut:
    search_problem = web_search.unavailable_reason()
    return ChatSessionOut(
        id=cs.id,
        uid=cs.uid,
        title=cs.title,
        search_enabled=cs.search_enabled,
        search_available=search_problem is None,
        search_unavailable_reason=search_problem,
        tools_enabled=cs.tools_enabled,
        created_at=cs.created_at,
        updated_at=cs.updated_at,
        message_count=message_count,
    )


def _message_out(
    cm: ChatMessage, uploads: list[ChatUploadOut] | None = None
) -> ChatMessageOut:
    return ChatMessageOut(
        uploads=uploads or [],
        id=cm.id,
        turn_id=cm.turn_id,
        role=cm.role,
        content=cm.content,
        activity=cm.activity,
        web_citations=[
            WebCitationOut.model_validate(citation) for citation in cm.web_citations
        ]
        if cm.web_citations
        else None,
        created_at=cm.created_at,
    )


def _turn_out(turn: ChatTurn) -> ChatTurnOut:
    return ChatTurnOut(
        id=turn.id,
        session_id=turn.session_id,
        status=turn.status.value,
        error_code=turn.error_code,
        created_at=turn.created_at,
        updated_at=turn.updated_at,
    )


async def _images_accepted() -> bool:
    """Whether the chat model accepts images (#0416)."""
    try:
        provider = llm.resolve().provider
        model = llm.route_for("chat", provider).model
        return await model_catalog.images_accepted(*([model] if model else []))
    except Exception:  # noqa: BLE001 - an unreadable list means no images
        return False


def _with_upload_notes(
    rows: list[ChatMessage], uploads: list[ChatUpload]
) -> list[ChatMessage]:
    """History as the model sees it: each user turn with its attachments note.

    A row with uploads is replaced by an unsaved copy whose content carries the
    note (#0415), so the stored message is never changed.
    """
    by_message: dict[int, list[tuple[str, str, int]]] = {}
    for upload in uploads:
        if upload.message_id is not None:
            by_message.setdefault(upload.message_id, []).append(
                (upload.name, upload.media_type, upload.size_bytes)
            )
    if not by_message:
        return rows
    return [
        ChatMessage(
            id=row.id,
            session_id=row.session_id,
            turn_id=row.turn_id,
            role=row.role,
            content=with_upload_note(row.content, by_message[row.id]),
            activity=row.activity,
            web_citations=row.web_citations,
            created_at=row.created_at,
        )
        if row.role == ChatRole.USER and row.id in by_message
        else row
        for row in rows
    ]


def _sse(payload: dict[str, object]) -> str:
    """Serialize one SSE ``data:`` frame (JSON), terminated by a blank line."""
    return f"data: {json.dumps(payload)}\n\n"


# Authorization note (#0185/#0186). Everything in this router except
# ``approve_grant`` is declared read-safe: chat sessions, messages, turns, tool
# audits, and grant *denial* are operational bookkeeping, not financial records
# or scheduled bills/deposits, so a ReadOnly requester keeps the full analytical
# agent. What protects the ledger is that a ReadOnly turn's agent is *built
# without* the financial-write tools (#0186), so no approval can ever be
# proposed, and that approving a grant is the one protected write here.
@router.get("/sessions", response_model=list[ChatSessionOut])
@read_safe
async def list_sessions(session: SessionDep) -> list[ChatSessionOut]:
    """All chat sessions, most recently updated first."""
    sessions = await repo.list_chat_sessions(session)
    counts = await repo.count_chat_messages_by_session(
        session, [chat_session.id for chat_session in sessions]
    )
    return [
        _session_out(chat_session, message_count=counts.get(chat_session.id, 0))
        for chat_session in sessions
    ]


@router.post(
    "/sessions", response_model=ChatSessionOut, status_code=status.HTTP_201_CREATED
)
@read_safe
async def create_session(
    body: ChatSessionCreate, session: SessionDep
) -> ChatSessionOut:
    _require_agent()
    cs = await repo.create_chat_session(
        session,
        title=body.title,
        search_enabled=body.search_enabled,
        tools_enabled=body.tools_enabled,
    )
    await session.commit()
    # Refresh server-defaulted columns (created_at/updated_at) so building the
    # schema does not lazily load expired attributes outside the async context.
    await session.refresh(cs)
    return _session_out(cs)


@router.patch("/sessions/{session_id}", response_model=ChatSessionOut)
@read_safe
async def update_session(
    session_id: int, body: ChatSessionUpdate, session: SessionDep
) -> ChatSessionOut:
    """Update a session's title and/or its search/data-access toggles (AC.10)."""
    _require_agent()
    cs = await repo.get_chat_session(session, session_id)
    if cs is None:
        raise HTTPException(status_code=404, detail="chat session not found")
    updates = body.model_dump(exclude_unset=True)
    await repo.update_chat_session(session, cs, updates)
    if updates.get("tools_enabled") is False:
        await session.flush()
        await chat_policies.clear_chat_rules(
            session, session_id, "data_access_disabled"
        )
    await session.commit()
    if updates.get("tools_enabled") is False and _APPROVALS is not None:
        _APPROVALS.cancel_mcp(session_id)
    # ``updated_at`` is a server-side ``onupdate`` value, so refresh the object
    # after commit to avoid a lazy load of expired attributes (see create below).
    await session.refresh(cs)
    return _session_out(cs)


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
@read_safe
async def delete_session(session_id: int, session: SessionDep) -> Response:
    """Soft-delete a session: hide it from the UI (archived). Its messages and
    tool-call audit rows are retained for training (AC.3); its local sandbox
    folder (#0399) and its uploads (#0413) are deleted."""
    _require_agent()
    chat_session = await repo.get_chat_session(session, session_id)
    if not await repo.delete_chat_session(session, session_id):
        raise HTTPException(status_code=404, detail="chat session not found")
    # Uploads are not kept after their chat is deleted (#0413).
    await repo.delete_chat_uploads(session, session_id)
    await chat_policies.clear_chat_rules(session, session_id, "chat_archived")
    await session.commit()
    if _APPROVALS is not None:
        _APPROVALS.cancel_mcp(session_id)
    # The chat's local sandbox folder, uploads included, goes with it (#0399).
    if chat_session is not None:
        sandbox.delete_session_folder(settings, chat_session.uid)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/sessions/{session_id}/messages", response_model=list[ChatMessageOut])
@read_safe
async def list_messages(session_id: int, session: SessionDep) -> list[ChatMessageOut]:
    """A session's messages in chronological order (multi-turn history, AC.4)."""
    chat_session = await repo.get_chat_session(session, session_id)
    if chat_session is None:
        raise HTTPException(status_code=404, detail="chat session not found")
    sent = [
        u
        for u in await repo.list_chat_uploads(session, session_id)
        if u.message_id is not None
    ]
    by_message: dict[int, list[ChatUploadOut]] = {}
    for upload, out in zip(
        sent, await uploads_out(session, chat_session, sent), strict=True
    ):
        assert upload.message_id is not None
        by_message.setdefault(upload.message_id, []).append(out)
    return [
        _message_out(m, by_message.get(m.id))
        for m in await repo.list_chat_messages(session, session_id)
    ]


@router.get("/sessions/{session_id}/turns", response_model=list[ChatTurnOut])
@read_safe
async def list_turns(session_id: int, session: SessionDep) -> list[ChatTurnOut]:
    """Inspectable accepted-turn ownership and terminal outcomes (#0123)."""
    if await repo.get_chat_session(session, session_id) is None:
        raise HTTPException(status_code=404, detail="chat session not found")
    return [_turn_out(turn) for turn in await repo.list_chat_turns(session, session_id)]


@router.post("/sessions/{session_id}/messages")
@read_safe
async def send_message(
    session_id: int,
    body: ChatMessageSend,
    session: SessionDep,
    identity: IdentityDep,
) -> StreamingResponse:
    """Persist the user message and stream the agent reply (and any approval
    requests) as SSE frames.

    Frames: ``{type:"token", text}`` … ``{type:"done", message_id, content}``,
    or ``{type:"error", detail}``; with data tools, also ``tool`` /
    ``approval_request`` / ``tool_result``. The generator uses its own dedicated
    async session and an outbox so a suspended write-tool approval never blocks
    delivery of its ``approval_request``.

    The requester's role reaches the agent build here (feature #0183, story
    #0186): a ReadOnly turn gets an agent with the financial-write tools absent,
    so it can never emit an ``approval_request`` for a protected mutation. This
    is a property of *this* request only — background work already in flight
    (scheduled classification, a running import job) is unaffected by who is
    currently viewing.
    """
    _require_agent()
    if len(body.content) > MAX_MESSAGE_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"message too long (max {MAX_MESSAGE_LENGTH} characters)",
        )
    chat_session = await repo.get_chat_session(session, session_id)
    if chat_session is None:
        raise HTTPException(status_code=404, detail="chat session not found")
    # Each attachment must be this chat's and not already sent (#0414).
    attachments: list[ChatUpload] = []
    for upload_id in dict.fromkeys(body.upload_ids):
        upload = await repo.get_chat_upload(session, session_id, upload_id)
        if upload is None or upload.message_id is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"upload {upload_id} is not an unsent upload in this chat",
            )
        attachments.append(upload)
    # The model sees each attachment's path and metadata, never its contents
    # (#0415); the stored message keeps only what the user typed.
    model_text = with_upload_note(
        body.content, [(a.name, a.media_type, a.size_bytes) for a in attachments]
    )
    agent_tool_settings = await repo.get_application_settings(session)
    query_financial_data_enabled = (
        agent_tool_settings.query_financial_data_enabled
        and await financial_query_available(settings)
    )
    # view_image exists only when every model the turn may use accepts images,
    # per the model list; unknown is no (#0416).
    image_input_enabled = chat_session.tools_enabled and await _images_accepted()
    # One sandbox backend per turn: Pyvisor when chosen and configured,
    # otherwise Pyodide (#0419). Resolved once, so a turn never changes backend.
    sandbox_backend = sandbox.effective_backend(
        settings_file.values()["sandbox_backend"], settings
    )

    # Claim a durable turn before accepting the message. The repository locks
    # the parent session row, and the DB also enforces one active row.
    turn = await repo.create_chat_turn(session, session_id)
    if turn is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="a chat turn is already active for this session",
        )

    # Persist the user message, deriving the title from the first message (AC.4);
    # a message of attachments alone is titled by their names.
    ensure_session_title(
        chat_session, body.content.strip() or ", ".join(a.name for a in attachments)
    )
    user_message = await repo.add_chat_message(
        session,
        session_id=session_id,
        turn_id=turn.id,
        role=ChatRole.USER,
        content=body.content,
    )
    for upload in attachments:
        upload.message_id = user_message.id
    await session.commit()

    # The liveness budgets are stored settings (#0201), read **once** here and
    # captured on the controller. A turn therefore keeps the budgets it started
    # with: a save made while it runs applies to the next turn started, and does
    # not move a deadline out from under a turn already in flight.
    stored = runtime_settings.current()
    controller = ChatTurnController(
        model_read_timeout_seconds=stored.chat_model_read_timeout_seconds,
        idle_timeout_seconds=stored.chat_model_idle_timeout_seconds,
        total_timeout_seconds=stored.chat_turn_timeout_seconds,
        model_retries=stored.chat_model_retries,
    )
    heartbeat_seconds = stored.chat_sse_heartbeat_seconds
    live_turn = _LiveTurn(controller=controller)
    _LIVE_TURNS[turn.id] = live_turn

    async def event_stream() -> AsyncIterator[str]:
        outbox = Outbox()
        approvals = _approvals()
        audit = AuditWriter(
            session_factory=SessionFactory, session_id=session_id, turn_id=turn.id
        )
        # Data-tool deps (feature #0070): the globally-unique Pyvisor session id
        # (``chat-<uid>``) and a real PyvisorClient when the base URL is set, via
        # the central seam (default branches — production values).
        deps = _build_data_deps(
            chat_session,
            settings_=settings,
            outbox=outbox,
            approvals=approvals,
            audit=audit,
            sandbox_backend=sandbox_backend,
            turn_id=turn.id,
        )
        runtime = ChatRuntime(
            # The effective backend the deps were built with, so the tools and
            # prompt match the sandbox that actually exists (#0398).
            sandbox_backend=deps.sandbox_backend,
            query_financial_data_enabled=query_financial_data_enabled,
            # Role-gated tool build (#0186): ReadOnly gets no financial-write
            # tools at all, rather than tools that would be refused.
            write_tools_enabled=identity.can_write,
            controller=controller,
            image_input_enabled=image_input_enabled,
        )
        deps.turn_active = controller.active
        deps.chat_admin = identity.can_write

        # Read the message history in a short-lived session. The durable agent
        # task below opens its own session for persistence, so a write approved
        # long after the request (even after the SSE client disconnects) still
        # executes and the completed reply is recorded.
        history_rows: list[ChatMessage] = []
        async with SessionFactory() as seed_session:
            history_rows = await repo.list_chat_messages(seed_session, session_id)
            session_uploads = await repo.list_chat_uploads(seed_session, session_id)
        prior = _with_upload_notes(
            history_rows[:-1] if history_rows else [], session_uploads
        )

        # Per-client forward queue. The durable task pushes SSE-ready frames
        # here; this generator only drains it, so the durable task keeps running
        # (holding the approval and, on completion, persisting) even if the
        # client disconnects mid-turn.
        client_queue: asyncio.Queue[dict[str, object]] = asyncio.Queue()
        _CLIENT_END: dict[str, object] = {"type": "_client_end"}

        async def run_agent() -> None:
            """Run the agent, forwarding its token/done/error frames into the
            shared outbox. Decoupling the model turn from the client connection
            is what lets a write approved later still finish this turn."""
            try:
                async with asyncio.timeout(controller.total_timeout_seconds):
                    if (
                        identity.can_write
                        and chat_session.tools_enabled
                        and learning_requested(body.content)
                    ):
                        async with SessionFactory() as proposal_db:
                            draft = await playbook_learning.create_draft(
                                proposal_db, session_id, before_turn=turn.id
                            )
                            await proposal_db.commit()
                            if draft is not None:
                                await outbox.put(
                                    {
                                        "type": "playbook_draft",
                                        "draft": draft_out(draft),
                                    }
                                )
                        answer = (
                            "Review the playbook draft and confirm the source outcome before saving."
                            if draft is not None
                            else "Complete a task in this chat before asking to save its procedure."
                        )
                        await outbox.put({"type": "done", "content": answer})
                        return
                    prompt = model_text
                    if identity.can_write and chat_session.tools_enabled:
                        async with SessionFactory() as lookup:
                            recalled = await playbook_recall.recall(
                                lookup,
                                body.content,
                                explicit=body.playbook_id,
                                account_id=body.playbook_account_id,
                            )
                            if recalled is not None:
                                await playbook_recall.check_references(lookup, recalled)
                        if recalled is not None:
                            await playbook_recall.check_services(recalled)
                            deps.playbook = recalled
                            await deps.check_playbook()
                            await outbox.put(recalled.activity())
                            prompt += recalled.model_note()
                    async for event in run_agent_response(
                        chat_session, prior, prompt, runtime, deps=deps
                    ):
                        await outbox.put(event)
            except TimeoutError:
                controller.expire()
                aborted = controller.aborted
                assert aborted is not None
                await outbox.put(
                    {
                        "type": "error",
                        "detail": aborted.detail,
                        "error_code": aborted.error_code,
                    }
                )
            except ChatTurnAborted as exc:
                await outbox.put(
                    {
                        "type": "error",
                        "detail": exc.detail,
                        "error_code": exc.error_code,
                    }
                )
            except asyncio.CancelledError:
                # Explicit Stop cancels the provider task so its underlying
                # HTTP request is closed. Publish a terminal frame first when
                # the client is still attached; the forwarder then persists no
                # assistant message and observes the already-cancelled turn.
                if controller.aborted is not None:
                    await outbox.put(
                        {
                            "type": "error",
                            "detail": controller.aborted.detail,
                            "error_code": controller.aborted.error_code,
                        }
                    )
                raise
            except Exception as exc:  # noqa: BLE001
                await outbox.put(
                    {"type": "error", "detail": f"Agent stream failed: {exc}"}
                )
            finally:
                await outbox.put(outbox.end_sentinel())

        async def forward_agent_events() -> None:
            """Own the turn to completion: drain the outbox, accumulate the
            within-turn activity trail, persist the assistant message on `done`,
            and forward every frame to the client queue. Runs on its own session
            so the result is recorded even if no client is connected to read it."""
            activity: list[dict[str, object]] = []
            terminal_error_code: str | None = None
            try:
                async with SessionFactory() as stream_session:
                    while True:
                        frame = await outbox.get()
                        if (
                            frame is outbox.end_sentinel()
                            or frame.get("type") == "_end"
                        ):
                            break
                        kind = str(frame["type"])
                        if kind == "error":
                            code = frame.get("error_code")
                            if isinstance(code, str):
                                terminal_error_code = code
                        if kind == "playbook_recalled":
                            activity.append(dict(frame))
                        if kind == "tool_result":
                            # Completed tool call (tool + kind + outcome) — the
                            # memory trail the next turn replays (see
                            # chat_service.render_activity).
                            activity.append(dict(frame))
                        elif kind == "subturn_result":
                            # A completed "Working" bubble's summary — persist
                            # it so the next turn sees what was done.
                            entry = {
                                "type": "subturn",
                                "title": frame.get("title"),
                                "summary": frame.get("summary"),
                            }
                            if frame.get("text") is not None:
                                entry["text"] = frame["text"]
                            activity.append(entry)
                        if kind == "done":
                            recovery = frame.get("recovery")
                            if isinstance(recovery, dict):
                                activity.append(
                                    {"type": "provider_failure", **recovery}
                                )
                            saved = await repo.add_chat_message(
                                stream_session,
                                session_id=session_id,
                                turn_id=turn.id,
                                role=ChatRole.ASSISTANT,
                                content=str(frame["content"]),
                                # An empty trail stores NULL, so a turn with no
                                # tool activity reads back as before #0051.
                                activity=activity or None,
                                web_citations=cast(
                                    list[dict[str, object]], frame.get("web_citations")
                                )
                                or None,
                            )
                            await repo.finish_chat_turn(
                                stream_session, turn.id, ChatTurnStatus.COMPLETED
                            )
                            await stream_session.commit()
                            client_queue.put_nowait(
                                {
                                    "type": "done",
                                    "message_id": saved.id,
                                    "content": str(frame["content"]),
                                    "web_citations": saved.web_citations or [],
                                    **(
                                        {"recovery": recovery}
                                        if isinstance(recovery, dict)
                                        else {}
                                    ),
                                }
                            )
                            continue
                        if kind == "token":
                            payload: dict[str, object] = {
                                "type": "token",
                                "text": str(frame["text"]),
                            }
                            # A Working bubble's streamed text is tagged with
                            # its `subturn` id; keep it so the frontend routes it
                            # to the bubble rather than the final answer.
                            if "subturn" in frame:
                                payload["subturn"] = frame["subturn"]
                            client_queue.put_nowait(payload)
                        else:
                            # tool / approval_request / tool_result / subturn_*
                            # / error — forward to the client as-is.
                            client_queue.put_nowait(dict(frame))
            finally:
                async with SessionFactory() as terminal_session:
                    durable_turn = await terminal_session.get(ChatTurn, turn.id)
                    if (
                        durable_turn is not None
                        and durable_turn.status == ChatTurnStatus.ACTIVE
                    ):
                        await repo.finish_chat_turn(
                            terminal_session,
                            turn.id,
                            ChatTurnStatus.FAILED,
                            error_code=terminal_error_code
                            or (
                                controller.aborted.error_code
                                if controller.aborted is not None
                                else "agent_stream_ended_without_response"
                            ),
                        )
                        await terminal_session.commit()
                approvals.cancel_turn(turn.id)
                if _LIVE_TURNS.get(turn.id) is live_turn:
                    _LIVE_TURNS.pop(turn.id, None)
                client_queue.put_nowait(_CLIENT_END)
                with suppress(asyncio.CancelledError):
                    await agent_task

        agent_task = asyncio.create_task(run_agent())
        live_turn.agent_task = agent_task
        forward_task = asyncio.create_task(forward_agent_events())

        client_queue.put_nowait({"type": "turn_started", "turn_id": turn.id})

        while True:
            try:
                frame = await asyncio.wait_for(
                    client_queue.get(), timeout=heartbeat_seconds
                )
            except TimeoutError:
                yield _sse(
                    {
                        "type": "heartbeat",
                        "turn_id": turn.id,
                        "elapsed_seconds": controller.elapsed_seconds(),
                    }
                )
                continue
            if frame is _CLIENT_END:
                break
            yield _sse(frame)
            if frame.get("type") in {"done", "error"}:
                break

        await forward_task

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@router.post(
    "/sessions/{session_id}/turns/{turn_id}/cancel", response_model=ChatTurnOut
)
@read_safe
async def cancel_turn(
    session_id: int, turn_id: int, session: SessionDep
) -> ChatTurnOut:
    """Idempotently stop the active turn owned by ``session_id``.

    The durable update commits before the in-process task is cancelled. This
    ordering makes a repeated Stop safe and gives the approved-write path a
    database row lock to coordinate against.
    """
    turn = await repo.cancel_chat_turn(session, session_id, turn_id)
    if turn is None:
        raise HTTPException(status_code=404, detail="chat turn not found")
    await session.refresh(turn)
    response = _turn_out(turn)
    await session.commit()

    approvals = _approvals()
    approvals.cancel_turn(turn_id)
    live_turn = _LIVE_TURNS.get(turn_id)
    if live_turn is not None:
        live_turn.controller.cancel()
        if live_turn.agent_task is not None and not live_turn.agent_task.done():
            live_turn.agent_task.cancel()
    return response


class ToolPolicyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: chat_mcp.ServiceId | Literal["builtin"]
    revision: str
    tool: chat_mcp.ToolName | None = None
    mode: chat_policies.PolicyChange


@router.get("/sessions/{session_id}/tool-policies")
async def tool_policies(session_id: int, session: SessionDep) -> dict[str, object]:
    from app.agent_tools import PROTECTED_WRITE_TOOL_NAMES

    chat = await repo.get_chat_session(session, session_id)
    if chat is None:
        raise HTTPException(404, "Chat session not found")
    rules = await chat_policies.load_rules(
        session, chat_policies.binding(settings), session_id
    )
    services = [
        _service_policy_rows(service, rules, session_id, chat.tools_enabled)
        for service in chat_mcp.registrations()
    ]
    builtins = []
    for name in sorted(await _registered_builtin_tools(session)):
        scope = chat_policies.builtin_scope(session_id, name)
        rule = chat_policies.direct(rules, scope)
        durable = rules.get((scope.service_id, scope.revision, name, 0))
        review = name in PROTECTED_WRITE_TOOL_NAMES
        builtins.append(
            {
                "name": name,
                "review": review,
                "opens_import_preview": name == "open_import",
                "policy": {
                    "tool": name,
                    "mode": rule.mode if rule else "prompt" if review else "always",
                    "direct": rule is not None,
                    "inherited": False,
                    "availability": "available"
                    if chat.tools_enabled
                    else "unavailable",
                    "durable_allow": durable is not None and durable.mode == "always",
                },
            }
        )
    return {
        "enabled": chat.tools_enabled,
        "services": services,
        "builtins": builtins,
        "builtin_revision": chat_policies.BUILTIN_REVISION,
        "history": await chat_policies.history(session, session_id),
    }


async def _registered_builtin_tools(session: AsyncSession) -> set[str]:
    from app.agent_tools import register_data_tools
    from app.tool_runtime import ChatDataRuntime

    builtin = FunctionToolset[ChatDataRuntime]()
    stored = await repo.get_application_settings(session)
    register_data_tools(
        builtin,
        sandbox_backend=sandbox.effective_backend(
            settings_file.values()["sandbox_backend"], settings
        ),
        query_financial_data_enabled=stored.query_financial_data_enabled,
        image_input_enabled=True,
    )
    return set(builtin.tools)


def _service_policy_rows(
    service: chat_mcp.Service,
    rules: chat_policies.Rules,
    session_id: int,
    enabled: bool,
) -> dict[str, object]:
    revision = service.approval_revision()
    scope = McpApprovalScope(session_id, service.id, revision)
    observed = chat_mcp.observed_tools.get(service.id)
    known = observed[1] if observed is not None and observed[0] == revision else None
    parent = chat_policies.direct(rules, scope)
    eligible = enabled and service.enabled and bool(service.tools)

    def row(tool: str | None) -> dict[str, object]:
        direct = chat_policies.direct(rules, replace(scope, tool=tool))
        active = direct or parent
        advertised = bool(known) if tool is None else tool in (known or ())
        availability = "unavailable"
        if eligible:
            availability = (
                "unknown"
                if known is None
                else "available"
                if advertised
                else "unavailable"
            )
        durable = rules.get((service.id, revision, tool or "", 0))
        return {
            "tool": tool,
            "mode": active.mode if active else "prompt",
            "direct": direct is not None,
            "inherited": direct is None and parent is not None and tool is not None,
            "availability": availability,
            "durable_allow": durable is not None and durable.mode == "always",
        }

    tools = [row(tool) for tool in service.tools]
    return {
        "id": service.id,
        "name": service.name,
        "revision": revision,
        "enabled": service.enabled,
        "policy": row(None),
        "tools": tools,
        "exceptions": sum(bool(tool["direct"]) for tool in tools),
    }


async def _update_tool_policy(
    session: AsyncSession,
    scope: McpApprovalScope,
    mode: chat_policies.PolicyChange,
    *,
    turn_id: int | None = None,
) -> None:
    chat = await repo.get_chat_session(session, scope.session_id)
    if chat is None:
        raise HTTPException(404, "Chat session not found")
    if mode in ("always", "session") and not chat.tools_enabled:
        raise HTTPException(409, "Enable Data access before allowing tools")
    if turn_id is not None and not await chat_policies.active(
        session, scope.session_id, turn_id
    ):
        raise HTTPException(409, "This chat turn is no longer eligible")
    if scope.service_id == chat_policies.BUILTIN_SERVICE:
        if (
            scope.revision != chat_policies.BUILTIN_REVISION
            or scope.tool not in await _registered_builtin_tools(session)
        ):
            raise HTTPException(409, "The built-in tool changed or is unavailable")
        if mode == "inherit":
            raise HTTPException(422, "Built-in tools use individual policies")
    elif chat_mcp.current(scope) is None:
        raise HTTPException(409, "The MCP registration changed or is disabled")
    owner = chat_policies.binding(settings, enroll=True)
    if owner is None:
        raise HTTPException(409, "Open a local database before changing policies")
    await chat_policies.change(session, owner=owner, scope=scope, mode=mode)


@router.put("/sessions/{session_id}/tool-policies", status_code=204)
async def update_tool_policy(
    session_id: int, body: ToolPolicyInput, session: SessionDep
) -> Response:
    if body.tool is None and body.mode == "inherit":
        raise HTTPException(422, "Only a tool can inherit from a service")
    await (await session.connection()).exec_driver_sql("BEGIN IMMEDIATE")
    await _update_tool_policy(
        session,
        McpApprovalScope(session_id, body.service_id, body.revision, body.tool),
        body.mode,
    )
    await session.commit()
    return Response(status_code=204)


@router.post("/grants/{grant_id}/approved")
async def approve_grant(
    grant_id: str,
    session: SessionDep,
    selection_ids: Annotated[list[str] | None, Body(embed=True)] = None,
    approve_for_chat: Annotated[bool, Body(embed=True)] = False,
    approve_tool_for_chat: Annotated[bool, Body(embed=True)] = False,
    chat_session_id: Annotated[int | None, Body(embed=True)] = None,
    chat_turn_id: Annotated[int | None, Body(embed=True)] = None,
) -> dict[str, str]:
    """Approve a pending write grant; the suspended write tool then executes."""
    broker = _approvals()
    async with broker.decision_lock:
        return await _approve_pending(
            broker,
            grant_id,
            session,
            selection_ids=selection_ids,
            approve_for_chat=approve_for_chat,
            approve_tool_for_chat=approve_tool_for_chat,
            chat_session_id=chat_session_id,
            chat_turn_id=chat_turn_id,
        )


async def _approve_pending(
    broker: PendingApprovalBroker,
    grant_id: str,
    session: AsyncSession,
    *,
    selection_ids: list[str] | None,
    approve_for_chat: bool,
    approve_tool_for_chat: bool,
    chat_session_id: int | None,
    chat_turn_id: int | None,
) -> dict[str, str]:
    proposal = broker.get_proposal(grant_id)
    if proposal is None or proposal.turn_id is None or not broker.pending(grant_id):
        if (
            selection_ids
            and chat_session_id is not None
            and chat_turn_id is not None
            and len(selection_ids) == 1
            and re.fullmatch(r"[a-f0-9]{32}", grant_id)
            and re.fullmatch(r"[a-f0-9]{32}", selection_ids[0])
            and not (approve_for_chat or approve_tool_for_chat)
        ):
            upload = await captured_attachment(
                session, f"{grant_id}.{selection_ids[0]}", session_id=chat_session_id
            )
            message = (
                await session.get(ChatMessage, upload.message_id)
                if upload and upload.message_id
                else None
            )
            if (
                message is not None
                and message.turn_id == chat_turn_id
                and await repo.get_chat_session(session, chat_session_id)
            ):
                return {"status": "ok"}
        raise HTTPException(404, "Grant not found or already resolved")
    scope = proposal.mcp_scope
    if proposal.kind == "attachment":
        if (
            selection_ids is None
            or len(selection_ids) != 1
            or approve_for_chat
            or approve_tool_for_chat
        ):
            raise HTTPException(422, "Select exactly one captured file to attach")
        if (
            scope is None
            or chat_session_id != scope.session_id
            or chat_turn_id != proposal.turn_id
        ):
            raise HTTPException(
                404, "This file is not offered in the specified chat turn"
            )
    if approve_for_chat or approve_tool_for_chat:
        if (
            scope is None
            or selection_ids is not None
            or (approve_tool_for_chat and (approve_for_chat or scope.tool is None))
        ):
            raise HTTPException(
                422, "This grant does not support approval for the chat"
            )
        await (await session.connection()).exec_driver_sql("BEGIN IMMEDIATE")
        if not broker.pending(grant_id):
            raise HTTPException(404, "Grant not found or already resolved")
        await _update_tool_policy(
            session,
            replace(scope, tool=None) if approve_for_chat else scope,
            "session",
            turn_id=proposal.turn_id,
        )
        await session.commit()
    elif scope is not None:
        if (
            not await chat_policies.active(session, scope.session_id, proposal.turn_id)
            or chat_mcp.current(scope) is None
        ):
            raise HTTPException(409, "This MCP call is no longer eligible")
    else:
        turn = await session.get(ChatTurn, proposal.turn_id)
        if turn is None or turn.status != ChatTurnStatus.ACTIVE:
            raise HTTPException(404, "Grant not found or already resolved")
    if not broker.resolve(grant_id, "approved", selection_ids=selection_ids):
        raise HTTPException(404, "Grant not found or already resolved")
    return {"status": "ok"}


# Denial is read-safe: it resolves operational approval state and can only
# prevent a change. Approval above is left protected, so a grant left pending by
# an Admin session cannot be approved from a ReadOnly one.
@router.post("/grants/{grant_id}/denied")
@read_safe
async def deny_grant(grant_id: str, session: SessionDep) -> dict[str, str]:
    """Deny a pending write grant; the write tool reports "not approved"."""
    broker = _approvals()
    async with broker.decision_lock:
        proposal = broker.get_proposal(grant_id)
        turn = (
            await session.get(ChatTurn, proposal.turn_id)
            if proposal and proposal.turn_id
            else None
        )
        if (
            turn is None
            or turn.status != ChatTurnStatus.ACTIVE
            or not broker.resolve(grant_id, "denied")
        ):
            raise HTTPException(
                status_code=404, detail="grant not found or already resolved"
            )
        return {"status": "ok"}
