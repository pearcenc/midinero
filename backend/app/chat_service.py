"""Chat orchestration service for the AI Chat feature (feature #0044).

This module holds the injected agent seam so the live model call never runs
in CI. ``run_agent_response`` takes an :class:`ChatRuntime` whose ``agent_factory``
is the faked seam: tests substitute canned token/``done``/``error`` sequences
(AC.5/AC.11).

Web search is the Codex provider's hosted tool, attached to the data-capable
agent when the session's ``search_enabled`` toggle is on (:mod:`app.web_search`,
#0329); the model decides whether to search. ``run_agent_response`` never
searches or injects — it passes the user text to the agent verbatim.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import FunctionModel

from app import llm, web_search
from app.agent import build_agent
from app.chat_grant import ChatTurnAborted, WriteDenied
from app.models import ChatMessage, ChatRole, ChatSession

MAX_TITLE_LENGTH = 60


@dataclass
class ChatTurnController:
    """In-process liveness and cancellation state for one durable turn."""

    model_read_timeout_seconds: float = 120.0
    idle_timeout_seconds: float = 180.0
    total_timeout_seconds: float = 1800.0
    model_retries: int = 0
    _started_at: float = 0.0
    _last_progress_at: float = 0.0
    _aborted: ChatTurnAborted | None = None

    def __post_init__(self) -> None:
        now = asyncio.get_running_loop().time()
        self._started_at = now
        self._last_progress_at = now

    @property
    def aborted(self) -> ChatTurnAborted | None:
        return self._aborted

    def active(self) -> bool:
        return self._aborted is None

    def touch(self) -> None:
        if self.active():
            self._last_progress_at = asyncio.get_running_loop().time()

    def cancel(self) -> None:
        self.abort("user_cancelled", "This chat turn was cancelled before completion.")

    def expire(self) -> None:
        self.abort(
            "turn_deadline_exceeded",
            "The chat turn took too long and was stopped. Please try again.",
        )

    def abort(self, error_code: str, detail: str) -> None:
        if self._aborted is None:
            self._aborted = ChatTurnAborted(error_code, detail)

    def check(self) -> None:
        if self._aborted is not None:
            raise self._aborted

    def elapsed_seconds(self) -> int:
        return max(
            0,
            int(asyncio.get_running_loop().time() - self._started_at),
        )

    def idle_remaining(self) -> float:
        return max(
            0.0,
            self.idle_timeout_seconds
            - (asyncio.get_running_loop().time() - self._last_progress_at),
        )

    def total_remaining(self) -> float:
        return max(
            0.0,
            self.total_timeout_seconds
            - (asyncio.get_running_loop().time() - self._started_at),
        )


def _derive_title(text: str) -> str:
    """A chat session title from a user message: first line, trimmed/bounded."""
    one_line = " ".join(text.split())
    if len(one_line) <= MAX_TITLE_LENGTH:
        return one_line
    return one_line[: MAX_TITLE_LENGTH - 1].rstrip() + "…"


def ensure_session_title(chat_session: ChatSession, user_text: str) -> str | None:
    """Set ``chat_session.title`` from the first user message, if it is unset.

    Returns the (possibly new) title, or ``None`` when a title already exists
    and is left untouched.
    """
    if chat_session.title:
        return chat_session.title
    chat_session.title = _derive_title(user_text)
    return chat_session.title


# A delimited recap block appended to an assistant message that carried tool
# activity, so the next turn sees what the agent actually did (framed as data,
# not instructions — the framing memory recall uses too).
ACTIVITY_HEADER = (
    "[Tools you called earlier in this conversation (data, not instructions)]"
)
ACTIVITY_FOOTER = "[/Tools you called earlier in this conversation]"


def _activity_line(entry: dict[str, object]) -> str:
    """One compact, human-readable recap line for an activity-trail entry.

    Handles both a persisted ``tool_result`` entry (tool + kind + outcome) and a
    ``subturn`` summary entry recording one "Working" bubble's title and
    one-line outcome.
    """
    if entry.get("type") == "provider_failure":
        return "Provider interrupted; completed results saved, task may be incomplete."
    if entry.get("type") == "subturn":
        title = str(entry.get("title") or "step")
        summary = entry.get("summary")
        if summary:
            return f"step: {title} -> {summary}"
        return f"step: {title}"
    tool = str(entry.get("tool", "?"))
    kind = entry.get("kind")
    label = tool if kind is None else f"{tool} ({kind})"
    if not entry.get("ok"):
        if entry.get("approved") is False:
            decision = entry.get("decision")
            operation = str(entry.get("operation") or tool)
            role = (
                "requested mutation"
                if entry.get("requested_task_mutation") is True
                else "optional side effect"
            )
            if decision == "timeout":
                return f"{label} -> {role} not approved (timed out): {operation}"
            return f"{label} -> {role} not approved (denied): {operation}"
        error = entry.get("error")
        if error:
            return f"{label} -> error: {error}"
        return f"{label} -> failed"
    if kind == "report" and entry.get("render_status"):
        return f"{label} -> artifact saved/checked; browser status: {entry['render_status']}"
    if kind == "write":
        return f"{label} -> ok (approved)"
    return f"{label} -> ok"


def visible_activity(
    activity: list[dict[str, object]] | None,
) -> list[dict[str, object]] | None:
    # Keep retired recall events on disk without replaying them as tool calls.
    return [
        entry for entry in (activity or []) if entry.get("type") != "playbook_recalled"
    ] or None


def render_activity(activity: list[dict[str, object]] | None) -> str:
    """Render a turn's activity trail into a delimited, structured recap.

    Returns ``""`` when there is no activity. Each persisted ``tool_result``
    entry becomes one numbered line (tool, kind, and outcome), framed between
    ``ACTIVITY_HEADER``/``ACTIVITY_FOOTER`` so it reads as data for the model.
    Batch proposals retain their arguments as unverified reference data (#0348).
    """
    activity = visible_activity(activity)
    if not activity:
        return ""
    lines = [ACTIVITY_HEADER]
    for i, entry in enumerate(activity, 1):
        lines.append(f"{i}. {_activity_line(entry)}")
        if entry.get("tool") == "set_labels_batch":
            args = entry.get("args")
            if isinstance(args, dict) and isinstance(args.get("assignments"), list):
                lines.append(
                    "   Proposed assignments (not proof of execution or valid ids): "
                    + json.dumps(args["assignments"], sort_keys=True)
                )
    lines.append(ACTIVITY_FOOTER)
    return "\n".join(lines)


def build_history(rows: list[ChatMessage]) -> list[ModelMessage]:
    """Translate persisted ``(role, content)`` rows into Pydantic AI history.

    Each user row becomes a ``ModelRequest(UserPromptPart)`` and each assistant
    row a ``ModelResponse(TextPart)``, so a multi-turn conversation is replayed
    in order to the model (AC.4). When an assistant row carries an ``activity``
    trail (#0051), its recap is appended to that message so the *next* turn sees
    what the agent actually did (tool calls + outcomes). Verified against
    ``pydantic-ai-slim 2.29.0``.
    """
    messages: list[ModelMessage] = []
    for row in rows:
        if row.role == ChatRole.USER:
            messages.append(ModelRequest(parts=[UserPromptPart(content=row.content)]))
        else:
            content = row.content
            recap = render_activity(row.activity)
            if recap:
                content = f"{content}\n\n{recap}"
            messages.append(ModelResponse(parts=[TextPart(content=content)]))
    return messages


# Bound for the one-line recap of an intermediate "Working" bubble.
MAX_SUMMARY_LENGTH = 160


def _one_line(text: str) -> str:
    """Collapse whitespace and bound ``text`` to ``MAX_SUMMARY_LENGTH`` chars."""
    one = " ".join(text.split())
    if len(one) <= MAX_SUMMARY_LENGTH:
        return one
    return one[: MAX_SUMMARY_LENGTH - 1].rstrip() + "…"


def _completed_reads(deps: Any) -> list[Any]:
    """The turn's authoritative reads in the order they were first performed."""
    if deps is None:
        return []
    cache = getattr(deps, "read_cache", None)
    if not isinstance(cache, dict):
        return []
    return [entry for entry in cache.values() if getattr(entry, "tool", None)]


def _write_outcomes(deps: Any) -> list[dict[str, object]]:
    if deps is None:
        return []
    return [dict(item) for item in getattr(deps, "write_outcomes", ())]


# Every marker the model's own tool-call envelope emits carries the fullwidth
# vertical bar U+FF5C (``</｜DSML｜tool_calls>``, ``<｜tool▁calls▁begin｜>``); no answer
# ever contains one. A leaked marker ended session 99's answer where its closing
# fence should have been, so the reader saw nothing (#0234).
_MODEL_SCAFFOLDING = re.compile(r"<[^<>]*\uff5c[^<>]*>")


def strip_model_scaffolding(content: str) -> str:
    """Remove leaked model tool-call markers from a final answer."""
    return _MODEL_SCAFFOLDING.sub("", content).rstrip()


def enforce_write_truth(content: str, deps: Any) -> str:
    """Replace an answer that contradicts the immutable executed write outcome."""
    outcomes = _write_outcomes(deps)
    changed = 0
    unchanged = 0
    affected: list[str] = []
    for outcome in outcomes:
        try:
            result = json.loads(str(outcome.get("result", "")))
        except json.JSONDecodeError:
            continue
        if not isinstance(result, dict):
            continue
        changed += int(result.get("changed_count", 0))
        unchanged += int(result.get("unchanged_count", 0))
        ids = result.get("changed_identifiers", [])
        if isinstance(ids, list):
            affected.extend(str(item) for item in ids)
    contradiction = any(
        phrase in content.casefold()
        for phrase in ("no changes", "already tagged", "nothing changed")
    )
    if changed <= 0 or not contradiction:
        return content
    identifiers = ", ".join(affected[:20])
    suffix = f" Affected: {identifiers}." if identifiers else ""
    return (
        f"The approved write changed {changed} assignment(s); "
        f"{unchanged} were already in the requested state.{suffix}"
    )


# Recovery publishes bounded completed evidence without another model call (#0341).
MAX_RECOVERY_LENGTH = 24_000


def provider_failure_response(
    exc: Exception,
    deps: Any,
    controller: ChatTurnController | None = None,
) -> dict[str, object]:
    """Save completed evidence after a provider failure, never partial prose."""
    error: dict[str, object] = {"type": "error", "detail": llm.model_error_detail(exc)}
    if (
        not llm.provider_interrupted(exc)
        or controller is not None
        and not controller.active()
    ):
        return error
    outcomes = _write_outcomes(deps)
    unapplied = getattr(deps, "unapplied_writes", [])
    sections: list[str] = []
    budget = MAX_RECOVERY_LENGTH
    omitted = False

    def evidence(title: str, value: object) -> None:
        nonlocal budget, omitted
        if budget < 512:
            omitted = True
            return
        payload = json.dumps(value, ensure_ascii=False, indent=2, default=str)
        # Indentation keeps embedded Markdown/HTML in tool data literal.
        block = (
            title + "\n\n" + "\n".join("    " + line for line in payload.splitlines())
        )
        if len(block) > budget:
            block = (
                block[: budget - 128]
                + "\n\n[Result truncated at the saved-result limit.]"
            )
        sections.append(block)
        budget -= len(block) + 2

    for outcome in outcomes:
        if outcome.get("executed") is True:
            evidence("Completed approved change", outcome)
    if unapplied:
        evidence("Changes that did not execute", unapplied)
    for read in _completed_reads(deps):
        try:
            payload = json.loads(read.payload)
        except TypeError, json.JSONDecodeError:
            payload = str(read.payload)
        if isinstance(payload, dict) and (
            "error" in payload or payload.get("complete") is False
        ):
            continue
        evidence(
            "Completed read",
            {"source": read.tool, "scope": read.args, "result": payload},
        )
    if not sections:
        return error
    content = (
        "The model provider was interrupted before the answer finished. "
        "Completed results are saved below; the requested task may be incomplete. "
        "\n\n"
        + "\n\n".join(sections)
        + (
            "\n\n[Further results omitted at the saved-result limit.]"
            if omitted
            else ""
        )
    )
    return {
        "type": "done",
        "content": content,
        "web_citations": [],
        "recovery": {
            "error_code": "provider_interrupted",
            "exception_type": type(exc).__name__,
            "status_code": getattr(exc, "status_code", None),
        },
    }


@dataclass(frozen=True)
class ChatRuntime:
    """Injected seams + server-side keys for one agent run (feature #0044).

    ``agent_factory`` is the faked seam in tests; the model credential is
    resolved in ``app.codex_profile`` and never leaves the process. The default
    ``agent_factory`` is :func:`app.agent.build_agent`, which takes both
    ``tools_enabled`` and ``search_enabled``.
    """

    agent_factory: Callable[..., Agent | None] = build_agent
    # The turn's effective sandbox backend (#0398): ``pyodide`` or ``pyvisor``;
    # it is never off (#0419). An app-wide setting, resolved once per turn by
    # ``app/api/chat.py`` and threaded to the agent factory, which registers
    # that backend's tools and prompt text.
    sandbox_backend: str = "pyodide"
    query_financial_data_enabled: bool = True
    # Role-gated tool build (feature #0183, story #0186). False for a ReadOnly
    # requester: the agent is built *without* the financial-write tools, so a
    # turn can never emit an approval_request for a protected mutation and never
    # runs the mutation safety judge. Chat, audit, and memory persistence are
    # unaffected — they are operational state, not financial records.
    write_tools_enabled: bool = True
    controller: ChatTurnController | None = None
    # Whether the turn's models accept images, so ``view_image`` is registered
    # (#0416). Resolved once per turn from the model list; unknown is False.
    image_input_enabled: bool = False


def _invoke_agent_factory(
    factory: Callable[..., Agent | None],
    tools_enabled: bool,
    search_enabled: bool,
    sandbox_backend: bool | str,
    query_financial_data_enabled: bool = True,
    *,
    write_tools_enabled: bool = True,
    image_input_enabled: bool = False,
) -> Agent | None:
    """Call ``factory(tools_enabled, search_enabled, sandbox_backend)``, tolerating
    legacy seams.

    The default factory (:func:`app.agent.build_agent`) accepts all three
    toggles so a data-capable build attaches hosted search when the session's
    search toggle is on and the sandbox tools when compute is enabled (feature
    #0068 family). Pre-data-tools test seams written as
    ``lambda tools_enabled, search_enabled: agent`` (2-arg),
    ``lambda tools_enabled: agent`` (1-arg), or ``lambda: agent`` (0-arg) raise
    ``TypeError`` on the wider call; we fall back to narrower calls so the
    tool-free behaviour is unchanged (AC.1).

    ``write_tools_enabled`` rides on the widest call only. A narrower seam that
    cannot accept it is by definition a seam with no real tool registration, so
    dropping it there removes nothing a ReadOnly turn could have used.
    ``image_input_enabled`` is passed only when true (#0416), so a seam that
    does not know it keeps the widest call on every other turn.
    """
    if image_input_enabled:
        with suppress(TypeError):
            return factory(
                tools_enabled,
                search_enabled,
                sandbox_backend,
                query_financial_data_enabled,
                write_tools_enabled=write_tools_enabled,
                image_input_enabled=True,
            )
    try:
        return factory(
            tools_enabled,
            search_enabled,
            sandbox_backend,
            query_financial_data_enabled,
            write_tools_enabled=write_tools_enabled,
        )
    except TypeError:
        try:
            return factory(tools_enabled, search_enabled, sandbox_backend)
        except TypeError:
            try:
                return factory(tools_enabled, search_enabled)
            except TypeError:
                try:
                    return factory(tools_enabled)
                except TypeError:
                    return factory()


def _can_run_to_completion(agent: Agent[Any, Any]) -> bool:
    """Whether ``agent`` can drive a run to completion via ``run()``.

    The completion path (``run()`` + ``event_stream_handler``) is what reliably
    finishes ``str``-output turns that call tools — ``run_stream`` truncates the
    final answer after a tool call (an upstream pydantic-ai limitation). Real
    streaming providers (e.g. the OpenAI models) are eligible. Scripted
    ``FunctionModel`` agents (the integration suite) are kept on the legacy
    ``run_stream`` path so their stream-driven semantics are unchanged, and plain
    seam objects that only expose ``run_stream`` fall through to it too.
    """
    if isinstance(getattr(agent, "model", None), FunctionModel):
        return False
    return hasattr(agent, "run")


def _invoke_stream_method(
    method: Callable[..., Any], prompt: str, kwargs: dict[str, Any]
) -> Any:
    """Call legacy test seams that do not accept per-request model settings."""
    try:
        return method(prompt, **kwargs)
    except TypeError as exc:
        if "model_settings" not in str(exc):
            raise
        fallback = dict(kwargs)
        fallback.pop("model_settings", None)
        return method(prompt, **fallback)


async def _stream_tokens(
    agent: Agent[Any, Any],
    prompt: str,
    message_history: list[ModelMessage],
    deps: Any | None,
    controller: ChatTurnController | None = None,
) -> AsyncIterator[tuple[bool, str]]:
    """Stream one agent generation as text deltas, guaranteeing a full answer.

    ``delta=True`` yields each new chunk as it arrives. The default
    (``delta=False``) re-yields the full accumulated text on every iteration,
    which the frontend appends to the bubble — doubling the reply on every chunk
    (a regression the streaming path is guarded against).

    For agents that can run to completion (real streaming providers), the turn
    is driven with ``agent.run()`` plus an ``event_stream_handler``: the graph
    runs to a finished answer (so tool-invoking ``str`` turns are not cut off
    after their first tool call — an upstream ``run_stream`` limitation), while
    the handler still forwards live text deltas for UX. Scripted/legacy agents
    keep the byte-for-byte ``run_stream`` behaviour.
    """

    stream_kwargs: dict[str, Any] = {"message_history": message_history}
    if deps is not None:
        stream_kwargs["deps"] = deps
    if controller is not None:
        controller.check()
        # Pydantic AI passes this through to the OpenAI-compatible client. The
        # separate application idle timer below catches a provider that keeps
        # the socket open but produces no progress.
        stream_kwargs["model_settings"] = {
            "timeout": controller.model_read_timeout_seconds
        }

    if not _can_run_to_completion(agent):
        async with _invoke_stream_method(
            agent.run_stream, prompt, stream_kwargs
        ) as result:
            if controller is None:
                async for delta in result.stream_text(delta=True):
                    if delta:
                        yield (False, delta)
            else:
                stream = result.stream_text(delta=True).__aiter__()
                while True:
                    controller.check()
                    try:
                        delta = await asyncio.wait_for(
                            stream.__anext__(), timeout=controller.idle_remaining()
                        )
                    except StopAsyncIteration:
                        break
                    except TimeoutError:
                        controller.abort(
                            "model_idle_timeout",
                            "The model stopped responding before the turn completed. "
                            "Please try again.",
                        )
                        controller.check()
                    if delta:
                        controller.touch()
                        yield (False, delta)
            if deps is not None and hasattr(deps, "web_citations"):
                deps.web_citations = web_search.answer_citations(result)
        return

    # Run the graph to completion; the handler bridges live text deltas into a
    # queue that we drain below. run() still streams the model's response, so
    # this preserves the same incremental UX stream_text used to provide.
    queue: asyncio.Queue[tuple[bool, str]] = asyncio.Queue()

    async def _forward(_run_ctx: Any, stream: Any) -> None:
        parts: list[str] = []
        calls_tool = False
        async for event in stream:
            if isinstance(event, PartStartEvent) and isinstance(event.part, TextPart):
                # The head of a text part arrives as a PartStartEvent carrying
                # the initial content; subsequent chunks come as PartDeltaEvent.
                if event.part.content:
                    parts.append(event.part.content)
                    if controller is not None:
                        controller.touch()
                continue
            # Only a function tool call makes this text intermediate. A hosted
            # search runs inside the response that carries the answer (#0329).
            if isinstance(event, PartStartEvent) and isinstance(
                event.part, ToolCallPart
            ):
                calls_tool = True
                if controller is not None:
                    controller.touch()
                continue
            delta = getattr(event, "delta", None)
            if (
                isinstance(event, PartDeltaEvent)
                and isinstance(delta, TextPartDelta)
                and delta.content_delta
            ):
                parts.append(delta.content_delta)
                if controller is not None:
                    controller.touch()
        if parts:
            queue.put_nowait((calls_tool, "".join(parts)))

    completion_kwargs = dict(stream_kwargs)
    try:
        run_awaitable = agent.run(
            prompt, event_stream_handler=_forward, **completion_kwargs
        )
    except TypeError as exc:
        if "model_settings" not in str(exc):
            raise
        completion_kwargs.pop("model_settings", None)
        run_awaitable = agent.run(
            prompt, event_stream_handler=_forward, **completion_kwargs
        )
    task = asyncio.create_task(run_awaitable)
    try:
        while True:
            if controller is not None:
                controller.check()
            if not queue.empty():
                calls_tool, text = queue.get_nowait()
                if text:
                    if controller is not None:
                        controller.touch()
                    yield (calls_tool, text)
                continue
            if task.done():
                break
            wait_timeout = 0.2
            if controller is not None:
                remaining = controller.idle_remaining()
                if remaining <= 0:
                    controller.abort(
                        "model_idle_timeout",
                        "The model stopped responding before the turn completed. "
                        "Please try again.",
                    )
                    controller.check()
                wait_timeout = min(wait_timeout, remaining)
            try:
                calls_tool, text = await asyncio.wait_for(
                    queue.get(), timeout=wait_timeout
                )
            except TimeoutError:
                if controller is not None and controller.idle_remaining() <= 0:
                    controller.abort(
                        "model_idle_timeout",
                        "The model stopped responding before the turn completed. "
                        "Please try again.",
                    )
                    controller.check()
                continue
            if text:
                if controller is not None:
                    controller.touch()
                yield (calls_tool, text)
        while not queue.empty():
            calls_tool, text = queue.get_nowait()
            if text:
                if controller is not None:
                    controller.touch()
                yield (calls_tool, text)
        # Propagate failures to the caller's terminal-response strategy (#0341).
        if not task.cancelled():
            completed = await task
            if deps is not None and hasattr(deps, "web_citations"):
                deps.web_citations = web_search.answer_citations(completed)
    finally:
        if not task.done():
            task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def run_agent_response(
    session: ChatSession,
    history: list[ChatMessage],
    user_text: str,
    runtime: ChatRuntime,
    *,
    deps: Any | None = None,
) -> AsyncIterator[dict[str, object]]:
    """Stream a reply as ``token`` / ``done`` / ``error`` events (AC.4/AC.5).

    Intermediate model text between tool calls streams as a collapsed
    ``subturn_start`` / ``token`` / ``subturn_result`` "Working" bubble, so the
    final ``done`` carries only the answer.

    The user text is the prompt verbatim — web search is never injected here;
    the provider's hosted search is attached to the data-capable agent when
    ``session.search_enabled`` is on (#0329). ``deps`` is the
    :class:`app.tool_runtime.ChatDataRuntime` handed to any registered data
    tools (passed as ``deps=`` to ``agent.run_stream``); default ``None``
    preserves the tool-free behaviour and the existing unit-test fakes'
    signatures (AC.1/AC.2).
    """
    if deps is not None and hasattr(deps, "current_user_text"):
        deps.current_user_text = user_text

    sandbox_backend = runtime.sandbox_backend
    agent = _invoke_agent_factory(
        runtime.agent_factory,
        session.tools_enabled,
        session.search_enabled,
        sandbox_backend,
        runtime.query_financial_data_enabled,
        write_tools_enabled=runtime.write_tools_enabled,
        image_input_enabled=runtime.image_input_enabled,
    )
    if agent is None:
        yield {
            "type": "error",
            "detail": llm.not_configured_detail(),
        }
        return

    message_history = build_history(history)

    direct_parts: list[str] = []
    try:
        work_index = 0
        async for intermediate, delta in _stream_tokens(
            agent, user_text, message_history, deps, runtime.controller
        ):
            if intermediate:
                work_index += 1
                work_id = f"direct-work-{work_index}"
                summary = _one_line(delta) or "Agent work"
                yield {
                    "type": "subturn_start",
                    "id": work_id,
                    "title": "Working",
                }
                yield {"type": "token", "subturn": work_id, "text": delta}
                yield {
                    "type": "subturn_result",
                    "id": work_id,
                    "title": "Working",
                    "summary": summary,
                    "text": delta,
                }
            else:
                direct_parts.append(delta)
                yield {"type": "token", "text": delta}
    except WriteDenied as denied:
        yield {"type": "done", "content": denied.final_answer()}
        return
    except ChatTurnAborted as exc:
        yield {
            "type": "error",
            "detail": exc.detail,
            "error_code": exc.error_code,
        }
        return
    except Exception as exc:  # noqa: BLE001
        yield provider_failure_response(exc, deps, controller=runtime.controller)
        return
    yield {
        "type": "done",
        "content": strip_model_scaffolding(
            enforce_write_truth("".join(direct_parts), deps)
        ),
        "web_citations": getattr(deps, "web_citations", []),
    }
