"""The ReadOnly chat-agent tool build (stories #0186, #0191).

Absence, not refusal: a ReadOnly session's agent is *built without* every write
tool — ``remember`` included, since approving is itself a protected write — so
the model plans only within what it can do instead of proposing an approval
nobody may grant. These tests run without a database or a provider.
"""

from __future__ import annotations

import inspect

import pytest
from conftest import configure_codex

import app.agent as agent_mod
import app.agent_tools as agent_tools_mod
import app.chat_service as chat_service
from app.agent import (
    CHAT_SYSTEM_PROMPT_DATA,
    build_agent,
    data_system_prompt,
    no_protected_write_tools,
)
from app.agent_tools import (
    PROTECTED_WRITE_TOOL_NAMES,
    WRITE_TOOL_NAMES,
)
from app.models import ChatSession
from app.web_search import HostedWebSearch


def _configured(monkeypatch: pytest.MonkeyPatch) -> None:
    configure_codex(monkeypatch)


def _tool_names(agent: object) -> set[str]:
    return set(agent._function_toolset.tools)


# --- what each build contains ----------------------------------------------


def test_read_only_build_omits_exactly_the_protected_write_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configured(monkeypatch)
    admin = build_agent(True, True, True, True)
    readonly = build_agent(True, True, True, True, write_tools_enabled=False)
    assert admin is not None and readonly is not None

    admin_tools, readonly_tools = _tool_names(admin), _tool_names(readonly)
    # open_import is not a write, but importing is unavailable to ReadOnly (#0417).
    assert admin_tools - readonly_tools == (
        set(PROTECTED_WRITE_TOOL_NAMES) - {"remember"}
    ) | {"open_import"}
    assert readonly_tools - admin_tools == set()


def test_read_only_build_keeps_every_read_analysis_and_sandbox_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configured(monkeypatch)
    readonly = build_agent(True, True, True, True, write_tools_enabled=False)
    assert readonly is not None
    tools = _tool_names(readonly)
    for kept in (
        "list_accounts",
        "get_account",
        "query_financial_data",
        "list_recurring",
        "read_forecast",
        "read_budget",
        "report_write",
        "report_read",
        "report_edit",
        "report_check",
        "list_labels",
        # The no-network sandbox writes into a per-session scratch directory.
        "sandbox_capabilities",
        "list_dir",
        "read_file",
        "write_file",
        "run_bash_cmd",
    ):
        assert kept in tools
    # Searching is a read too: the provider's hosted search stays attached.
    assert any(
        isinstance(getattr(tool, "__self__", None), HostedWebSearch)
        for tool in readonly._cap_native_tools
    )


def test_admin_build_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    _configured(monkeypatch)
    admin = build_agent(True, True, True, True)
    default = build_agent(True, True, True, True, write_tools_enabled=True)
    assert admin is not None and default is not None
    assert _tool_names(admin) == _tool_names(default)
    assert _tool_names(admin) >= PROTECTED_WRITE_TOOL_NAMES - {"remember"}


def test_protected_set_is_every_write_tool_with_no_exception() -> None:
    """One rule, no exception — including ``remember`` (#0191)."""
    assert PROTECTED_WRITE_TOOL_NAMES == WRITE_TOOL_NAMES
    assert "remember" in PROTECTED_WRITE_TOOL_NAMES


def test_read_only_build_omits_both_memory_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configured(monkeypatch)
    readonly = build_agent(True, True, True, True, write_tools_enabled=False)
    assert readonly is not None
    tools = _tool_names(readonly)
    assert "remember" not in tools
    assert "search_memories" not in tools


def test_build_fails_closed_if_a_write_tool_slips_into_a_read_only_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configured(monkeypatch)
    real_register = agent_tools_mod.register_data_tools

    def _sabotaged(agent, **kwargs):
        kwargs["write_tools_enabled"] = True  # ignore the ReadOnly request
        return real_register(agent, **kwargs)

    monkeypatch.setattr(agent_tools_mod, "register_data_tools", _sabotaged)
    with pytest.raises(agent_mod.ForbiddenToolError):
        build_agent(True, False, False, True, write_tools_enabled=False)


def test_no_protected_write_tools_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    _configured(monkeypatch)
    admin = build_agent(True, False, False, True)
    readonly = build_agent(True, False, False, True, write_tools_enabled=False)
    assert admin is not None and readonly is not None
    assert no_protected_write_tools(readonly) is True
    assert no_protected_write_tools(admin) is False
    assert no_protected_write_tools(object()) is True  # type: ignore[arg-type]


# --- no reachable financial-mutation approval -------------------------------


def _approval_emitting_tools() -> set[str]:
    """Tool functions whose body goes through the single approval gate."""
    emitting = set()
    for name in (
        agent_tools_mod.DATA_TOOL_ALLOWLIST | agent_tools_mod.DISABLED_MEMORY_TOOL_NAMES
    ):
        func = getattr(agent_tools_mod, name, None)
        if func is None or not callable(func):
            continue
        try:
            source = inspect.getsource(func)
        except OSError, TypeError:  # pragma: no cover - defensive
            continue
        if "_run_write(" in source:
            emitting.add(name)
    return emitting


def test_only_write_tools_can_emit_an_approval_request() -> None:
    """``_run_write`` is the sole emitter, and only write tools call it."""
    assert _approval_emitting_tools() == set(WRITE_TOOL_NAMES)


def test_read_only_build_cannot_emit_any_approval_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ReadOnly turn can raise no approval card of any kind (#0191).

    Every card — and therefore every safety-judge run, which happens inside the
    same gate — is unreachable because no tool that would raise one is
    registered.
    """
    _configured(monkeypatch)
    readonly = build_agent(True, True, True, True, write_tools_enabled=False)
    assert readonly is not None
    assert _tool_names(readonly) & _approval_emitting_tools() == set()
    assert _tool_names(readonly) & set(PROTECTED_WRITE_TOOL_NAMES) == set()


# --- persona ----------------------------------------------------------------


def test_read_only_persona_explains_the_limitation() -> None:
    read_only = data_system_prompt(
        CHAT_SYSTEM_PROMPT_DATA,
        query_financial_data_enabled=True,
        write_tools_enabled=False,
    )
    admin = data_system_prompt(
        CHAT_SYSTEM_PROMPT_DATA, query_financial_data_enabled=True
    )
    assert "This session is read-only" in read_only
    assert "remember something" in read_only
    assert "approved playbooks supplied for this request" in admin
    assert "read-only" not in admin.replace("read-only analysis", "")
    assert read_only.startswith(admin)


# --- the write-only workflows -----------------------------------------------


async def test_a_read_only_turn_never_enters_a_label_applying_workflow() -> None:
    """The role reaches the build, the write-only workflows stay off, and the
    turn resolves with no ``approval_request`` frame (#0191)."""
    captured: list[dict[str, object]] = []

    class _Agent:
        def run_stream(self, prompt, *, message_history=None, deps=None):
            class _Result:
                async def stream_text(self, delta: bool = True):
                    yield "ok"

                async def __aenter__(self_inner):
                    return self_inner

                async def __aexit__(self_inner, *_exc):
                    return False

            return _Result()

    def factory(*args, **kwargs):
        captured.append(kwargs)
        return _Agent()

    runtime = chat_service.ChatRuntime(
        agent_factory=factory,
        write_tools_enabled=False,
    )
    session = ChatSession(id=1, title=None, search_enabled=False, tools_enabled=True)
    events = [
        event
        async for event in chat_service.run_agent_response(
            session, [], "label everything from the latest import", runtime
        )
    ]
    assert [event["type"] for event in events] == ["token", "done"]
    assert not [event for event in events if event["type"] == "approval_request"]
    assert captured, "the agent factory was never called"
    assert captured[0]["write_tools_enabled"] is False
    assert "labelling_only" not in captured[0]
    assert "classification_only" not in captured[0]


def test_budget_read_needs_no_sql(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configured(monkeypatch)
    agent = build_agent(True, False, False, False, write_tools_enabled=False)
    assert agent is not None
    tools = _tool_names(agent)
    assert "read_budget" in tools
    assert "query_financial_data" not in tools
