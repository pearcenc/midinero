"""Runtime dependencies handed to the agent's data tools (feature #0044).

Tools receive a ``RunContext[ChatDataRuntime]`` as ``ctx``, so ``ctx.deps`` is
a :class:`ChatDataRuntime` carrying the server-side seams each tool needs: a
session factory (each tool opens its **own** isolated session), the per-stream
approval broker + outbox, an audit writer, and an optional safety-judge seam.
The runtime also carries the owning chat ``session_id`` so every audit row
links back to its session.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import repositories as repo
from app import sandbox
from app.chat_grant import ChatTurnAborted, PendingApprovalBroker
from app.chat_uploads import UPLOADS
from app.config import Settings
from app.db import SessionFactory
from app.models import ChatSession
from app.pyvisor_client import PyvisorClient, compute_session_id
from app.sql_query import execute_financial_query

if TYPE_CHECKING:
    from app.playbook_recall import RecalledPlaybook

# A single outbound SSE frame. Tools push these into the outbox; ``event_stream``
# is the single consumer that drains them (see app/api/chat.py).
Frame = dict[str, Any]
# The sentinel that closes the outbox when ``run_agent_response`` completes.
_OUTBOX_END: Frame = {"type": "_end"}


class McpAccessChanged(RuntimeError):
    """The client credential or access changed before an approved write."""


class Outbox:
    """The shared asyncio queue every frame source pushes into and the SSE
    consumer drains from (single-consumer outbox, no deadlock on a suspended
    write-tool ``await``).
    """

    def __init__(self) -> None:
        self._queue: asyncio.Queue[Frame] = asyncio.Queue()

    async def put(self, frame: Frame) -> None:
        await self._queue.put(frame)

    async def get(self) -> Frame:
        return await self._queue.get()

    @staticmethod
    def end_sentinel() -> Frame:
        return _OUTBOX_END


class AuditWriter:
    """Persist ``chat_tool_calls`` audit rows on their own short session."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        session_id: int,
        turn_id: int | None = None,
    ) -> None:
        self._session_factory = session_factory
        self.session_id = session_id
        self.turn_id = turn_id
        self._raw_args: dict[str, dict[str, Any]] = {}
        self._started_calls: dict[str, int] = {}

    def capture_raw_args(self, tool_call_id: str | None, args: object) -> None:
        """Retain one model call's pre-validation argument object in memory."""
        if tool_call_id is None:
            return
        parsed: object = args
        if isinstance(args, str):
            try:
                parsed = json.loads(args)
            except json.JSONDecodeError:
                parsed = {"$raw_json": args}
        self._raw_args[tool_call_id] = (
            dict(parsed) if isinstance(parsed, dict) else {"$raw_json": args}
        )

    def consume_raw_args(
        self, tool_call_id: str | None, fallback: dict[str, Any]
    ) -> dict[str, Any]:
        """Return captured args exactly once, preserving omitted versus null."""
        if tool_call_id is None:
            return fallback
        return self._raw_args.pop(tool_call_id, fallback)

    def capture_started_call(self, tool_call_id: str | None, call_id: int) -> None:
        if tool_call_id is not None:
            self._started_calls[tool_call_id] = call_id

    def consume_started_call(self, tool_call_id: str | None) -> int | None:
        if tool_call_id is None:
            return None
        return self._started_calls.pop(tool_call_id, None)

    async def record_start(
        self,
        *,
        tool_name: str,
        args: dict[str, Any],
        kind: str,
        safety_verdict: str,
    ) -> int:
        """Insert a pending audit row and return its id (decision ``none``)."""
        from app import repositories as repo

        async with self._session_factory() as session:
            row = await repo.create_chat_tool_call(
                session,
                session_id=self.session_id,
                tool_name=tool_name,
                args=args,
                kind=kind,
                safety_verdict=safety_verdict,
                turn_id=self.turn_id,
            )
            await session.commit()
            return row.id

    async def record_decision(
        self,
        chat_tool_call_id: int,
        *,
        human_decision: str,
        executed: bool,
        terminal_status: str | None = None,
        error_code: str | None = None,
        approval_selection: dict[str, object] | None = None,
        session: AsyncSession | None = None,
    ) -> None:
        """Record the decision with the write transaction when one is supplied."""
        from app import repositories as repo

        if session is not None:
            await repo.update_chat_tool_call_decision(
                session,
                chat_tool_call_id,
                human_decision=human_decision,
                executed=executed,
                terminal_status=terminal_status,
                error_code=error_code,
                approval_selection=approval_selection,
            )
            return
        async with self._session_factory() as own_session:
            await self.record_decision(
                chat_tool_call_id,
                human_decision=human_decision,
                executed=executed,
                terminal_status=terminal_status,
                error_code=error_code,
                approval_selection=approval_selection,
                session=own_session,
            )
            await own_session.commit()

    async def record_outcome(
        self,
        chat_tool_call_id: int,
        *,
        terminal_status: str,
        error_code: str | None = None,
    ) -> None:
        """Record a read/refusal outcome while preserving exact arguments."""
        from app import repositories as repo

        async with self._session_factory() as session:
            await repo.update_chat_tool_call_outcome(
                session,
                chat_tool_call_id,
                terminal_status=terminal_status,
                error_code=error_code,
            )
            await session.commit()

    async def record_assessment(
        self, chat_tool_call_id: int, *, safety_verdict: str
    ) -> None:
        """Finalize the safety assessment without changing submitted arguments."""
        from app import repositories as repo

        async with self._session_factory() as session:
            await repo.update_chat_tool_call_assessment(
                session,
                chat_tool_call_id,
                safety_verdict=safety_verdict,
            )
            await session.commit()


@dataclass
class CachedRead:
    """One authoritative read already performed in this logical turn (#0182).

    ``payload`` is the exact JSON string the tool returned, so a repeat of the
    same ``(tool, args)`` is served without touching the database, and
    provider-failure recovery quotes the real result (#0341).
    """

    tool: str
    args: dict[str, Any]
    payload: str
    reuse_count: int = 0


@dataclass
class ChatDataRuntime:
    """The ``deps=`` object passed to ``agent.run_stream`` for data tools."""

    session_factory: async_sessionmaker[AsyncSession]
    settings: Settings
    session_id: int
    approvals: PendingApprovalBroker
    outbox: Outbox
    audit: AuditWriter
    turn_id: int | None = None
    # Optional isolated safety-judge seam (faked in tests; None = skip).
    safety_judge: Callable[..., Awaitable[str]] | None = None
    # The session's search toggle; the provider's hosted search is attached
    # only when it is on (#0329). ``web_search_calls`` counts this turn's
    # searches, read back from the provider's responses, against the bound.
    search_enabled: bool = False
    web_search_calls: int = 0
    web_page_reads: int = 0
    web_citations: list[dict[str, Any]] = field(default_factory=list)
    # Restricted SQL seam. The default opens only the separately configured
    # read-only connection; tests inject a callable and never need credentials.
    financial_query: Callable[[Settings, str], Awaitable[str]] = execute_financial_query
    # The sandbox the tools use (#0398, #0399): ``sandbox_backend`` is this
    # turn's effective backend (``pyodide``/``pyvisor``) and ``sandbox`` the
    # :class:`app.sandbox.Sandbox` behind it, built once per turn by
    # ``app/api/chat.py``. ``None`` means the tools say the sandbox is not
    # configured.
    sandbox_backend: str = "pyodide"
    sandbox: Any | None = None
    # The backend's copy of this chat's uploads (#0413), which ``view_image``
    # reads whichever sandbox is active (#0416). ``None`` with no database file.
    uploads_dir: Path | None = None
    mcp: bool = False
    chat_admin: bool = False
    playbook: RecalledPlaybook | None = None
    mcp_generation: UUID | None = None
    # Shorthand for a Pyvisor-shaped client (``run(session_id, command,
    # timeout)``) and its session id: when set, and ``sandbox`` is not,
    # ``__post_init__`` wraps them in an :class:`app.sandbox.PyvisorSandbox`.
    # Tests use it; production passes ``sandbox``.
    compute_enabled: bool = False
    compute_client: Any | None = None
    pyvisor_session_id: str | None = None
    # The controller is intentionally a callback seam so the tool runtime does
    # not own the HTTP task or a second cancellation registry.
    turn_active: Callable[[], bool] | None = None
    # Per-stream serialization of gated writes (#0052 fix). pydantic-ai runs all
    # tool calls in one model response concurrently, so without a lock several
    # write tools would each surface their own ``approval_request`` and await —
    # blocking the whole turn until every grant is resolved. ``_run_write`` holds
    # this lock across the approve/execute section so only one approval card is
    # ever outstanding at a time; the others emit their request only after the
    # previous write resolves.
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Per-turn record of gated writes that did NOT execute (denied, timed out,
    # refused, or failed after approval), in order. Populated by
    # ``app.agent_tools._run_write``; provider-failure recovery reports them as
    # not executed (#0062, #0341).
    unapplied_writes: list[str] = field(default_factory=list)
    # Exact deterministic reads are reusable only inside this logical turn.
    # Insertion-ordered, so recovery lists completed reads in order (#0341).
    read_cache: dict[str, CachedRead] = field(default_factory=dict)
    # Immutable successful write outcomes correct a contradicting answer (#0125).
    write_outcomes: list[dict[str, Any]] = field(default_factory=list)
    successful_write_tools: set[str] = field(default_factory=set)
    # Structured write decisions survive tool-call boundaries within the turn.
    write_decisions: list[dict[str, Any]] = field(default_factory=list)
    # The current user request lets ``remember`` distinguish an explicitly
    # requested durable memory from an incidental side effect.
    current_user_text: str = ""

    def __post_init__(self) -> None:
        if (
            self.sandbox is None
            and self.compute_enabled
            and self.compute_client is not None
            and self.pyvisor_session_id is not None
        ):
            from app.sandbox import PyvisorSandbox

            self.sandbox = PyvisorSandbox(
                self.compute_client, self.pyvisor_session_id, self.settings
            )
            self.sandbox_backend = "pyvisor"

    async def emit(self, frame: Frame) -> None:
        """Push one SSE frame into the outbox."""
        if self.turn_active is not None and not self.turn_active():
            raise ChatTurnAborted(
                "user_cancelled", "This chat turn was cancelled before completion."
            )
        await self.outbox.put(dict(frame))

    @asynccontextmanager
    async def approved_write_session(
        self, *, atomic: bool
    ) -> AsyncIterator[AsyncSession]:
        async with self.session_factory() as outer:
            if not atomic:
                yield outer
                return
            connection = await outer.connection()
            # SQLite must hold a real write transaction before any savepoint.
            # A service's commit releases its savepoint, not this transaction.
            await connection.exec_driver_sql("BEGIN IMMEDIATE")
            if self.mcp:
                access = await repo.get_mcp_access(outer)
                if access is None or access.generation != self.mcp_generation:
                    raise McpAccessChanged(
                        "MCP access changed. Reconnect and request a new confirmation."
                    )
            async with AsyncSession(
                bind=connection,
                join_transaction_mode="create_savepoint",
                expire_on_commit=False,
            ) as inner:
                yield inner
                await inner.commit()
            await outer.commit()

    async def check_playbook(self, session: AsyncSession | None = None) -> None:
        if self.playbook is None:
            return
        from app.playbook_recall import ensure_current

        if session is not None:
            await ensure_current(session, self.playbook, self.session_id, self.turn_id)
            return
        async with self.session_factory() as lookup:
            await self.check_playbook(lookup)

    async def lock_active_turn(self, session: AsyncSession) -> None:
        """Lock the durable turn immediately before an approved write.

        Cancellation takes the same row lock. Therefore a cancellation that
        wins first prevents the write, while a write already holding the lock
        commits before cancellation becomes durable; no write can begin after
        the durable cancelled state.
        """
        await self.check_playbook(session)
        if self.turn_id is None:
            return
        from app.models import ChatTurn, ChatTurnStatus

        turn = await session.get(ChatTurn, self.turn_id, with_for_update=True)
        if turn is None or turn.status != ChatTurnStatus.ACTIVE:
            raise ChatTurnAborted(
                "user_cancelled", "This chat turn was cancelled before completion."
            )


def build_data_runtime(
    chat_session: ChatSession,
    *,
    settings_: Settings,
    outbox: Outbox,
    approvals: PendingApprovalBroker,
    audit: AuditWriter,
    sandbox_backend: str | None = None,
    compute_client_factory: Callable[[Settings], object | None] | None = None,
    pyvisor_session_id_override: str | None = None,
    turn_id: int | None = None,
    mcp: bool = False,
    mcp_generation: UUID | None = None,
) -> ChatDataRuntime:
    """Build the data-tool runtime for a chat turn or MCP call.

    ``sandbox_backend`` is the turn's effective backend (#0398); omitted, it is
    ``pyvisor`` when ``pyvisor_base_url`` is set and ``pyodide`` otherwise. For
    Pyvisor, ``compute_client_factory`` (defaults to the real
    :class:`app.pyvisor_client.PyvisorClient`) and ``pyvisor_session_id_override``
    (defaults to ``compute_session_id(chat_session.uid)``) are test seams. For
    Pyodide the sandbox is the owner's local folder (#0399). MCP uses its own
    namespace on either backend and has no chat uploads.
    """
    backend = (
        sandbox_backend
        if sandbox_backend is not None
        else ("pyvisor" if settings_.pyvisor_base_url else "pyodide")
    )
    compute_client: object | None = None
    local: object | None = None
    if backend == "pyvisor":
        if compute_client_factory is not None:
            compute_client = compute_client_factory(settings_)
        else:
            compute_client = PyvisorClient(
                settings_.pyvisor_base_url,
                poll_deadline=settings_.pyvisor_poll_timeout_seconds,
            )
    else:
        local = sandbox.local_sandbox(settings_, chat_session.uid, mcp=mcp)
    folder = (
        sandbox.session_folder(settings_, chat_session.uid)
        if not mcp and getattr(settings_, "database_url", None)
        else None
    )
    pyvisor_session_id = (
        pyvisor_session_id_override
        if pyvisor_session_id_override is not None
        else f"mcp-{chat_session.uid.hex}"
        if mcp
        else compute_session_id(chat_session.uid)
    )
    return ChatDataRuntime(
        session_factory=SessionFactory,
        settings=settings_,
        session_id=chat_session.id,
        turn_id=turn_id,
        pyvisor_session_id=pyvisor_session_id,
        approvals=approvals,
        outbox=outbox,
        audit=audit,
        search_enabled=chat_session.search_enabled,
        sandbox_backend=backend,
        sandbox=local,
        mcp=mcp,
        mcp_generation=mcp_generation,
        uploads_dir=folder / UPLOADS if folder is not None else None,
        # Pyvisor: ChatDataRuntime wraps the client in a PyvisorSandbox.
        compute_enabled=backend == "pyvisor",
        compute_client=compute_client,
    )
