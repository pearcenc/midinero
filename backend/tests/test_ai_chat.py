"""DB-free unit tests for the AI Chat modules (feature #0044).

Covers the pure framing (history building) and the agent builder's tool-free
invariant (AC.2). The only intentionally untested-in-CI surface is the live
model call, which is out of scope by design.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic_ai.messages import PartStartEvent, TextPart, ToolCallPart

import app.agent as agent_mod
import app.chat_service as chat_service
from app import codex_profile, llm
from app.chat_grant import WriteDenied
from app.models import ChatMessage, ChatRole, ChatSession
from app.tool_runtime import CachedRead

# ---- agent builder (AC.2) -----------------------------------------------------


def test_agent_unconfigured_returns_none() -> None:
    # conftest points CODEX_HOME at an empty directory: no profile, no agent.
    assert agent_mod.build_agent() is None


def test_agent_has_no_tools_and_uses_the_codex_profile(
    codex_configured: Path,
) -> None:
    agent = agent_mod.build_agent()
    assert agent is not None
    assert agent_mod.has_tools(agent) is False
    # The profile's provider (built-in openai, #0326) and its built-in default
    # model (#0330).
    assert agent._model.model_name == llm.BUILT_IN_ROUTES["chat"].model
    base_url = str(agent._model.client.base_url).rstrip("/")
    assert base_url == "https://api.openai.com/v1"


def test_stored_chat_model_overrides_the_profile(
    codex_configured: Path, stored_settings: Any
) -> None:
    stored_settings(chat_model="override/Model")
    agent = agent_mod.build_agent()
    assert agent is not None
    assert agent._model.model_name == "override/Model"


def test_has_tools_true_when_a_tool_is_registered(codex_configured: Path) -> None:
    agent = agent_mod.build_agent()
    assert agent is not None

    @agent.tool_plain
    def _add(a: int, b: int) -> int:
        """Add two numbers."""
        return a + b

    assert agent_mod.has_tools(agent) is True


# ---- history building (AC.4) ---------------------------------------------------


def test_build_history_orders_user_then_assistant() -> None:
    rows = [
        ChatMessage(id=1, session_id=1, role=ChatRole.USER, content="hi"),
        ChatMessage(id=2, session_id=1, role=ChatRole.ASSISTANT, content="yo"),
        ChatMessage(id=3, session_id=1, role=ChatRole.USER, content="again"),
    ]
    history = chat_service.build_history(rows)
    assert len(history) == 3
    # user request -> assistant response -> user request, in order
    assert history[0].kind == "request"
    assert history[1].kind == "response"
    assert history[2].kind == "request"


def test_derive_title_truncates_and_collapses() -> None:
    assert chat_service._derive_title("  Hello   world  ") == "Hello world"
    long = "x" * 200
    title = chat_service._derive_title(long)
    assert len(title) == 60 and title.endswith("…")


# ---- within-turn activity trail (#0051) ---------------------------------------


def test_render_activity_empty() -> None:
    assert chat_service.render_activity(None) == ""
    assert chat_service.render_activity([]) == ""


def test_retired_playbook_recall_is_not_replayed() -> None:
    recall = {"type": "playbook_recalled", "title": "Synthetic procedure"}
    result = {"type": "tool_result", "tool": "list_accounts", "ok": True}
    activity: list[dict[str, object]] = [recall, result]
    assert chat_service.visible_activity(activity) == [result]
    assert chat_service.render_activity(activity) == chat_service.render_activity(
        [result]
    )
    assert chat_service.render_activity([recall]) == ""
    assert activity == [recall, result]


def test_render_activity_orders_entries() -> None:
    activity = [
        {"type": "tool_result", "tool": "read_forecast", "kind": "read", "ok": True},
        {
            "type": "tool_result",
            "tool": "create_ledger_entry",
            "kind": "write",
            "ok": True,
            "approved": True,
        },
    ]
    block = chat_service.render_activity(activity)
    assert block.startswith(chat_service.ACTIVITY_HEADER)
    assert block.endswith(chat_service.ACTIVITY_FOOTER)
    assert "1. read_forecast (read) -> ok" in block
    assert "2. create_ledger_entry (write) -> ok (approved)" in block


def test_render_activity_subturn_entries() -> None:
    line = chat_service._activity_line(
        {"type": "subturn", "title": "Search used F-150 price", "summary": "3 results"}
    )
    assert line == "step: Search used F-150 price -> 3 results"
    block = chat_service.render_activity(
        [
            {
                "type": "tool_result",
                "tool": "read_forecast",
                "kind": "read",
                "ok": True,
            },
            {
                "type": "subturn",
                "title": "Read forecast",
                "summary": "balance $4,200",
            },
        ]
    )
    assert "1. read_forecast (read) -> ok" in block
    assert "2. step: Read forecast -> balance $4,200" in block


def test_render_activity_write_outcomes() -> None:
    denied = chat_service._activity_line(
        {
            "type": "tool_result",
            "tool": "create_recurring",
            "kind": "write",
            "ok": False,
            "approved": False,
            "decision": "denied",
        }
    )
    assert denied == (
        "create_recurring (write) -> optional side effect not approved (denied): "
        "create_recurring"
    )
    timeout = chat_service._activity_line(
        {
            "type": "tool_result",
            "tool": "create_recurring",
            "kind": "write",
            "ok": False,
            "approved": False,
            "decision": "timeout",
        }
    )
    assert timeout == (
        "create_recurring (write) -> optional side effect not approved (timed out): "
        "create_recurring"
    )
    exact = chat_service._activity_line(
        {
            "type": "tool_result",
            "tool": "set_labels_batch",
            "kind": "write",
            "ok": False,
            "approved": False,
            "decision": "denied",
            "operation": "Apply Groceries to 150 ledger entries",
            "requested_task_mutation": True,
            "executed": False,
        }
    )
    assert exact.endswith(
        "requested mutation not approved (denied): Apply Groceries to 150 ledger entries"
    )
    error = chat_service._activity_line(
        {
            "type": "tool_result",
            "tool": "query_financial_data",
            "kind": "read",
            "ok": False,
            "error": "boom",
        }
    )
    assert error == "query_financial_data (read) -> error: boom"


def test_build_history_replays_activity_into_next_turn() -> None:
    rows = [
        ChatMessage(
            id=1, session_id=1, role=ChatRole.USER, content="look up my forecast"
        ),
        ChatMessage(
            id=2,
            session_id=1,
            role=ChatRole.ASSISTANT,
            content="here it is",
            activity=[
                {
                    "type": "tool_result",
                    "tool": "read_forecast",
                    "kind": "read",
                    "ok": True,
                }
            ],
        ),
        ChatMessage(
            id=3, session_id=1, role=ChatRole.USER, content="now sum the bills"
        ),
    ]
    history = chat_service.build_history(rows)
    # The second turn sees the first turn's tool activity, not just its reply.
    assistant = history[1]
    assert assistant.kind == "response"
    recap = assistant.parts[0].content
    assert recap.startswith("here it is\n\n")
    assert chat_service.ACTIVITY_HEADER in recap
    assert "1. read_forecast (read) -> ok" in recap
    # A later user turn is unaffected (no recap leaking into a request).
    assert history[2].kind == "request"


# ---- run_agent_response: web search is never injected ------------------------


class _CapturingAgent:
    """Fake agent recording the prompt it received and yielding canned tokens.

    A plain object (no ``_function_toolset``), so ``has_tools(agent)`` correctly
    returns False — the tool-free invariant holds in both search states.
    """

    def __init__(self, chunks: list[str]) -> None:
        self.chunks = chunks
        self.captured: dict = {}

    def run_stream(self, prompt: str, *, message_history=None, deps=None):
        self.captured["prompt"] = prompt
        self.captured["history"] = message_history
        self.captured["deps"] = deps
        chunks = self.chunks

        class _Result:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc) -> bool:
                return False

            async def _gen(self):
                for chunk in chunks:
                    yield chunk

            def stream_text(self, *, delta: bool = False):
                async def _gen():
                    # Mirror pydantic-ai's real semantics (2.29.0): `delta=True`
                    # yields each new chunk, `False` (default) re-yields the full
                    # accumulated text on every iteration. Making the fake faithful
                    # means the delta assertions below fail if `delta=True` is
                    # ever dropped from the service call.
                    acc = ""
                    for chunk in chunks:
                        acc += chunk
                        yield chunk if delta else acc

                return _gen()

        return _Result()


class _DenyingAgent:
    """Agent seam that raises one structured requested-write denial."""

    def run_stream(self, prompt: str, *, message_history=None, deps=None):
        class _Result:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc) -> bool:
                return False

            def stream_text(self, *, delta: bool = False):
                async def _gen():
                    raise WriteDenied(
                        tool="set_labels_batch",
                        operation="Apply Groceries to 88 ledger entries",
                    )
                    yield ""  # pragma: no cover - makes this an async generator

                return _gen()

        return _Result()


def _runtime(agent: object) -> chat_service.ChatRuntime:
    return chat_service.ChatRuntime(
        agent_factory=lambda: agent,
    )


def _session(search_enabled: bool) -> ChatSession:
    return ChatSession(id=1, title=None, search_enabled=search_enabled)


async def test_search_enabled_no_auto_search_verbatim_prompt() -> None:
    agent = _CapturingAgent(["tok1", "tok2"])
    session = _session(search_enabled=True)
    events = [
        e
        async for e in chat_service.run_agent_response(
            session, [], "what's the weather?", _runtime(agent)
        )
    ]
    # The provider searches when the model asks it to; run_agent_response never
    # searches itself, even with search_enabled on; the user text is the prompt.
    assert agent.captured["prompt"] == "what's the weather?"
    assert [e["type"] for e in events] == ["token", "token", "done"]
    assert events[0]["text"] == "tok1" and events[1]["text"] == "tok2"
    assert events[2]["content"] == "tok1tok2"
    assert agent_mod.has_tools(agent) is False


async def test_search_disabled_passes_the_prompt_verbatim() -> None:
    agent = _CapturingAgent(["reply"])
    session = _session(search_enabled=False)
    events = [
        e
        async for e in chat_service.run_agent_response(
            session, [], "plain question", _runtime(agent)
        )
    ]
    assert [e["type"] for e in events] == ["token", "done"]
    assert agent.captured["prompt"] == "plain question"
    assert agent_mod.has_tools(agent) is False


async def test_ordinary_and_authoritative_scalar_turns_keep_direct_streaming() -> None:
    for request in ("Hello there", "What is the total number of matching entries?"):
        agent = _CapturingAgent(["tok1", "tok2"])
        deps = SimpleNamespace(unapplied_writes=[])
        events = [
            event
            async for event in chat_service.run_agent_response(
                _session(False), [], request, _runtime(agent), deps=deps
            )
        ]
        assert [event["type"] for event in events] == ["token", "token", "done"]


async def test_run_agent_response_unconfigured_agent_yields_error() -> None:
    runtime = chat_service.ChatRuntime(
        agent_factory=lambda: None,
    )
    events = [
        e
        async for e in chat_service.run_agent_response(
            _session(False), [], "hi", runtime
        )
    ]
    assert events == [
        {
            "type": "error",
            "detail": (
                "AI chat is not configured: no Codex profile at "
                f"{codex_profile.codex_home()}; sign in under Settings › AI capabilities, or run "
                "`codex login`, then retry."
            ),
        }
    ]


class _RaisingAgent:
    """Fake agent whose stream raises — models a provider 401 / network error."""

    def run_stream(self, prompt, *, message_history=None):
        class _Bad:
            async def __aenter__(self):
                raise RuntimeError("upstream down")

            async def __aexit__(self, *exc) -> bool:
                return False

        return _Bad()


async def test_run_agent_response_model_failure_surfaces_error_event() -> None:
    runtime = chat_service.ChatRuntime(
        agent_factory=lambda: _RaisingAgent(),
    )
    events = [
        e
        async for e in chat_service.run_agent_response(
            _session(False), [], "hi", runtime
        )
    ]
    # A clean stream error, never a truncated stream / 500.
    assert events == [
        {"type": "error", "detail": "Model request failed: upstream down"}
    ]


async def test_run_agent_response_model_idle_timeout_is_terminal() -> None:
    class _SilentAgent:
        def run_stream(self, prompt, *, message_history=None):
            class _Result:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, *exc) -> bool:
                    return False

                def stream_text(self, *, delta=False):
                    async def _gen():
                        await asyncio.Event().wait()
                        yield "never"

                    return _gen()

            return _Result()

    controller = chat_service.ChatTurnController(idle_timeout_seconds=0.01)
    runtime = chat_service.ChatRuntime(
        agent_factory=lambda: _SilentAgent(),
        controller=controller,
    )
    events = [
        event
        async for event in chat_service.run_agent_response(
            _session(False), [], "hi", runtime
        )
    ]
    assert events == [
        {
            "type": "error",
            "detail": "The model stopped responding before the turn completed. Please try again.",
            "error_code": "model_idle_timeout",
        }
    ]


async def test_chat_turn_controller_lifecycle_and_deadlines() -> None:
    controller = chat_service.ChatTurnController(
        idle_timeout_seconds=0.01,
        total_timeout_seconds=0.01,
    )
    assert controller.active()
    assert controller.aborted is None
    assert controller.elapsed_seconds() >= 0
    assert controller.idle_remaining() > 0
    assert controller.total_remaining() > 0

    controller.touch()
    controller.cancel()
    assert not controller.active()
    assert controller.aborted is not None
    assert controller.aborted.error_code == "user_cancelled"
    with pytest.raises(chat_service.ChatTurnAborted, match="cancelled"):
        controller.check()

    # The first terminal reason wins, including over a later deadline expiry.
    controller.expire()
    assert controller.aborted.error_code == "user_cancelled"

    expired = chat_service.ChatTurnController()
    expired.expire()
    assert expired.aborted is not None
    assert expired.aborted.error_code == "turn_deadline_exceeded"


class _CompletingStreamAgent:
    """Fake agent exposing only ``run()`` + ``event_stream_handler``.

    Models a real streaming-provider agent (e.g. the OpenAI model in
    production): the turn is driven to completion via ``run()``, which forwards
    live text deltas through the handler. Guards the streaming-truncation bug
    where ``run_stream()`` cut a tool-invoking ``str`` turn off after its
    preamble — ``run_agent_response`` must route this agent through the
    completion path and surface the full answer.
    """

    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.captured: dict = {}

    async def run(
        self, user_prompt, *, event_stream_handler=None, message_history=None, deps=None
    ):
        self.captured["prompt"] = user_prompt
        self.captured["history"] = message_history
        answer = self.answer

        class _Stream:
            def __aiter__(self):
                async def _gen():
                    yield PartStartEvent(index=0, part=TextPart(content=answer))

                return _gen()

        if event_stream_handler is not None:
            await event_stream_handler(None, _Stream())

        class _Result:
            output = self.answer

        return _Result()


async def test_run_agent_response_completion_path_yields_full_answer() -> None:
    # A tool-invoking str turn must come back complete via run()+handler, not a
    # truncated preamble from run_stream().
    answer = "Here are your top five largest bills: 1) Example Water, 2) Car Insurance."
    agent = _CompletingStreamAgent(answer)
    runtime = chat_service.ChatRuntime(
        agent_factory=lambda: agent,
    )
    events = [
        e
        async for e in chat_service.run_agent_response(
            _session(False), [], "top five bills?", runtime
        )
    ]
    assert agent.captured["prompt"] == "top five bills?"
    assert [e["type"] for e in events] == ["token", "done"]
    assert events[0]["text"] == answer
    assert events[1]["content"] == answer


async def test_direct_tool_cycles_keep_work_out_of_final_answer() -> None:
    class _MultiCycleAgent(_CompletingStreamAgent):
        async def run(self, user_prompt, *, event_stream_handler=None, **_kwargs):
            cycles = [
                ("I’ll query the ledger.", "query_financial_data"),
                ("That looks like dining; I’ll research the merchant.", "web_search"),
                ("You spent $42.00 at Example Bistro.", None),
            ]
            for text, tool in cycles:
                events = [PartStartEvent(index=0, part=TextPart(content=text))]
                if tool:
                    events.append(
                        PartStartEvent(
                            index=1, part=ToolCallPart(tool_name=tool, args={})
                        )
                    )

                class _Stream:
                    def __init__(self, stream_events):
                        self.stream_events = stream_events

                    def __aiter__(self):
                        async def _gen():
                            for event in self.stream_events:
                                yield event

                        return _gen()

                await event_stream_handler(None, _Stream(events))

            return SimpleNamespace(output=cycles[-1][0])

    runtime = chat_service.ChatRuntime(
        agent_factory=lambda: _MultiCycleAgent("unused"),
    )
    events = [
        event
        async for event in chat_service.run_agent_response(
            _session(False), [], "classify dinner", runtime
        )
    ]

    assert [event["type"] for event in events] == [
        "subturn_start",
        "token",
        "subturn_result",
        "subturn_start",
        "token",
        "subturn_result",
        "token",
        "done",
    ]
    assert events[-1]["content"] == "You spent $42.00 at Example Bistro."
    assert "inspect the ledger" not in str(events[-1]["content"])
    assert events[1]["subturn"] == "direct-work-1"
    assert events[4]["subturn"] == "direct-work-2"


def test_one_line_collapses_and_bounds() -> None:
    assert chat_service._one_line("  a   b   ") == "a b"
    long = "y" * 300
    clipped = chat_service._one_line(long)
    assert len(clipped) == chat_service.MAX_SUMMARY_LENGTH and clipped.endswith("…")


def test_executed_write_cannot_be_erased_by_no_changes_claim() -> None:
    deps = type(
        "Deps",
        (),
        {
            "write_outcomes": [
                {
                    "tool": "set_labels_batch",
                    "executed": True,
                    "result": (
                        '{"changed_count":2,"unchanged_count":1,'
                        '"changed_identifiers":["ledger:7:label:3","ledger:9:label:3"]}'
                    ),
                }
            ]
        },
    )()
    corrected = chat_service.enforce_write_truth(
        "No changes were needed; these were already labelled.", deps
    )
    assert "changed 2 assignment(s)" in corrected
    assert "ledger:7:label:3" in corrected


def test_final_answer_drops_leaked_model_tool_call_scaffolding() -> None:
    # Session 99 ended its answer on its own tool-call envelope where the
    # closing ```html fence should have been (#0234). The envelope never
    # reaches stored content; the answer around it is untouched.
    leaked = (
        "```html\n<table><tr><td>1250.00</td></tr></table>\n"
        "</\uff5cDSML\uff5cparameter>\n</\uff5cDSML\uff5cinvoke>\n"
        "</\uff5cDSML\uff5ctool_calls>"
    )
    cleaned = chat_service.strip_model_scaffolding(leaked)
    assert "DSML" not in cleaned
    assert cleaned.endswith("<table><tr><td>1250.00</td></tr></table>")
    # Ordinary HTML the persona asks for is left alone.
    plain = "```html\n<table><tr><td>1250.00</td></tr></table>\n```"
    assert chat_service.strip_model_scaffolding(plain) == plain


@pytest.mark.parametrize(
    "user_prompt",
    [
        "Compare Q1 spending with Q2 spending.",
        "Analyze all Google Workspace transactions in 2026.",
        "Forecast my checking balance next week.",
        "Analyze my actual spending versus my projected spending for 2026. "
        "Basically, average all my spending in 2026, by category, and then "
        "compare it to the current scheduled bills.",
        "I totally want to edit a bill.",
        "Label every grocery transaction from the newest import, but wait for my review.",
        "Replace Food with Groceries on these entries.",
    ],
)
async def test_ordinary_finance_turn_uses_general_build(
    user_prompt: str,
) -> None:
    agent = _CapturingAgent(["answer"])
    captured: dict[str, object] = {}

    def factory(*args, **kwargs):
        captured.update(kwargs)
        return agent

    runtime = chat_service.ChatRuntime(agent_factory=factory)
    events = [
        event
        async for event in chat_service.run_agent_response(
            ChatSession(id=1, title=None, search_enabled=True, tools_enabled=True),
            [],
            user_prompt,
            runtime,
        )
    ]
    assert events[-1] == {"type": "done", "content": "answer", "web_citations": []}
    assert "analysis_only" not in captured
    assert "labelling_only" not in captured
    assert "classification_only" not in captured
    assert agent.captured["prompt"] == user_prompt


async def test_requested_denial_is_specific() -> None:
    runtime = _runtime(_DenyingAgent())
    events = [
        event
        async for event in chat_service.run_agent_response(
            _session(False), [], "perform the requested action", runtime
        )
    ]
    final = str(events[-1]["content"])
    assert "Apply Groceries to 88 ledger entries" in final
    assert "did not execute" in final
    assert "that change" not in final


async def test_optional_denial_state_does_not_abort_the_turn() -> None:
    agent = _CapturingAgent(["truthful completed-work summary"])
    deps = SimpleNamespace(
        current_user_text="",
        classification_action_active=False,
        classification_request_text="",
        write_decisions=[
            {
                "tool": "remember",
                "operation": "Remember unresolved task state",
                "decision": "denied",
                "executed": False,
                "requested_task_mutation": False,
            }
        ],
        unapplied_writes=[],
        write_outcomes=[],
    )
    events = [
        event
        async for event in chat_service.run_agent_response(
            _session(False), [], "finish the requested task", _runtime(agent), deps=deps
        )
    ]
    final = str(events[-1]["content"])
    assert "denied that change" not in final.casefold()
    assert "completed" in final


def test_persona_prompts_stay_concise_and_avoid_rework() -> None:
    assert "Keep the answer concise" in agent_mod.CHAT_SYSTEM_PROMPT_DATA
    assert "do not repeat an authoritative read" in agent_mod.CHAT_SYSTEM_PROMPT_DATA
    assert "latest_import_*" in agent_mod._SQL_QUERY_PROMPT
    assert "entry_kind <> 'transfer'" in agent_mod._SQL_QUERY_PROMPT


@pytest.mark.parametrize("outcome", ["denied", "invalid", "approved"])
def test_history_preserves_exact_batch_references_without_claiming_execution(outcome):
    row = ChatMessage(
        id=1,
        session_id=1,
        role=ChatRole.ASSISTANT,
        content="Dining Out",
        activity=[
            {
                "tool": "set_labels_batch",
                "kind": "write",
                "ok": outcome == "approved",
                "approved": outcome != "denied",
                "decision": outcome,
                "args": {
                    "assignments": [
                        {"label_id": 4, "entry_ids": [8, 9]},
                        {"label_id": None, "entry_ids": [10]},
                    ]
                },
            }
        ],
    )
    recap = chat_service.build_history([row])[0].parts[0].content
    assert '"label_id": 4' in recap
    assert '"entry_ids": [8, 9]' in recap
    assert '{"entry_ids": [10], "label_id": null}' in recap
    assert "not proof of execution or valid ids" in recap
    if outcome == "denied":
        assert "not approved (denied)" in recap


def test_history_does_not_replay_arbitrary_tool_arguments_or_read_results():
    recap = chat_service.render_activity(
        [
            {
                "tool": "remember",
                "kind": "write",
                "ok": True,
                "args": {"content": "unrelated working state"},
            },
            {
                "tool": "list_labels",
                "kind": "read",
                "ok": True,
                "result": "financial payload",
            },
        ]
    )
    assert "unrelated working state" not in recap
    assert "financial payload" not in recap


async def test_provider_interruption_preserves_completed_results_without_replay() -> (
    None
):
    import httpx2

    calls: list[str] = []
    deps = SimpleNamespace(
        read_cache={}, write_outcomes=[], unapplied_writes=[], write_decisions=[]
    )

    async def failing(agent, prompt, history, runtime, controller):
        calls.append(prompt)
        runtime.read_cache["sql"] = CachedRead(
            tool="query_financial_data",
            args={"sql": "SELECT '2026-Q1' AS quarter, '123.45' AS spending"},
            payload='{"columns":["quarter","spending"],"rows":[["2026-Q1","123.45"]],"complete":true}',
        )
        yield False, "Unfinished claim that must not be saved"
        raise httpx2.RemoteProtocolError("incomplete chunked read")

    from unittest.mock import patch

    with patch.object(chat_service, "_stream_tokens", failing):
        events = [
            e
            async for e in chat_service.run_agent_response(
                _session(True),
                [],
                "Quarter one spending?",
                chat_service.ChatRuntime(agent_factory=lambda: object()),
                deps=deps,
            )
        ]
    assert len(calls) == 1
    final = events[-1]
    assert final["type"] == "done"
    assert final["recovery"]["error_code"] == "provider_interrupted"
    assert "123.45" in final["content"] and "2026-Q1" in final["content"]
    assert "Unfinished claim" not in final["content"]
    assert "may be incomplete" in final["content"]
    assert final["web_citations"] == []
    assert not any(e["type"] == "error" for e in events)


def test_provider_failure_preserves_write_truth() -> None:
    import httpx2

    deps = SimpleNamespace(
        write_outcomes=[
            {
                "tool": "apply_tags_batch",
                "executed": True,
                "result": '{"changed_count":1,"changed_identifiers":["entry:42"]}',
            }
        ],
        unapplied_writes=["create_payee refused"],
        read_cache={},
    )
    result = chat_service.provider_failure_response(
        httpx2.ReadError("connection lost"), deps
    )
    assert result["type"] == "done"
    assert "Completed approved change" in result["content"]
    assert "entry:42" in result["content"]
    assert "Changes that did not execute" in result["content"]
    assert "create_payee refused" in result["content"]


@pytest.mark.parametrize(
    "kind",
    ["no_results", "tool_error", "incomplete_read", "configuration", "programming"],
)
def test_provider_recovery_requires_useful_evidence_and_a_provider_failure(
    kind: str,
) -> None:
    import httpx2
    from pydantic_ai.exceptions import ModelHTTPError

    payload = (
        '{"error":"query refused"}'
        if kind == "tool_error"
        else '{"complete":false,"rows":[]}'
    )
    deps = SimpleNamespace(
        read_cache={}
        if kind == "no_results"
        else {"read": CachedRead(tool="query_financial_data", args={}, payload=payload)}
    )
    exc = (
        ModelHTTPError(401, "fake")
        if kind == "configuration"
        else ValueError("bug")
        if kind == "programming"
        else httpx2.ReadError("lost")
    )
    assert chat_service.provider_failure_response(exc, deps)["type"] == "error"


async def test_cancelled_controller_cannot_recover_provider_failure() -> None:
    import httpx2

    deps = SimpleNamespace(
        write_outcomes=[{"tool": "apply_tags_batch", "executed": True, "result": "{}"}]
    )
    controller = chat_service.ChatTurnController()
    controller.cancel()
    result = chat_service.provider_failure_response(
        httpx2.ReadError("lost"), deps, controller=controller
    )
    assert result["type"] == "error"


def test_provider_recovery_bounds_large_results_and_renders_data_literally() -> None:
    import httpx2

    deps = SimpleNamespace(
        read_cache={
            str(i): CachedRead(
                tool="query_financial_data",
                args={},
                payload='{"merchant":"```<script>not markup</script>'
                + "x" * 30000
                + '"}',
            )
            for i in range(10)
        }
    )
    result = chat_service.provider_failure_response(httpx2.ReadError("lost"), deps)
    assert result["type"] == "done"
    assert len(result["content"]) <= chat_service.MAX_RECOVERY_LENGTH + 512
    assert "truncated" in result["content"]
    assert "Further results omitted" in result["content"]
