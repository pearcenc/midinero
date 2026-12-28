"""DB-free unit tests for agent data tools: guard, build, deps, broker, judge.

Covers the forbidden-tool guard (AC.6), the tool-free/tool-bearing build
(AC.1/AC.2), the deps pass-through (AC.2/AC.4 mechanics), the in-process
approval broker (AC.4 timeout/safety), and the safety-judge parsing. The
DB-backed round-trips live in ``tests/test_agent_tools_integration.py``.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import uuid
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import configure_codex
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

import app.agent as agent_mod
import app.agent_tools as agent_tools_mod
import app.safety_judge as judge
import app.tool_safety as tool_safety
from app.agent_tools import DATA_TOOL_ALLOWLIST
from app.chat_grant import ApprovalProposal, PendingApprovalBroker
from app.chat_service import ChatRuntime, run_agent_response
from app.models import ChatSession
from app.safety_judge import JudgeError
from app.tool_runtime import ChatDataRuntime, Outbox
from app.web_search import HostedWebSearch

# ---- agent build / guard (AC.1/AC.6) ----------------------------------------


def test_activity_args_only_truncates_bash_command() -> None:
    command = "x" * 140
    assert agent_tools_mod._activity_args(
        "run_bash_cmd", {"command": command, "timeout_seconds": 30}
    ) == {"command": "x" * 100, "timeout_seconds": 30}
    ordinary = {"query": "merchant", "limit": 25}
    assert agent_tools_mod._activity_args("query_financial_data", ordinary) == ordinary
    assert ordinary == {"query": "merchant", "limit": 25}


class _CountingAudit:
    """Minimal audit seam: `_read` only needs a start id back."""

    def __init__(self) -> None:
        self.started: list[str] = []

    async def record_start(self, *, tool_name: str, **_: Any) -> int:
        self.started.append(tool_name)
        return len(self.started)


def _cache_runtime() -> Any:
    calls: list[int] = []

    class _Session:
        async def __aenter__(self) -> Any:
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

    runtime = ChatDataRuntime(
        session_factory=lambda: _Session(),  # type: ignore[arg-type]
        settings=SimpleNamespace(),  # type: ignore[arg-type]
        session_id=1,
        approvals=SimpleNamespace(),  # type: ignore[arg-type]
        outbox=Outbox(),
        audit=_CountingAudit(),  # type: ignore[arg-type]
    )
    return runtime, calls


def test_repeated_identical_read_is_served_from_the_turn_cache() -> None:
    # A turn that re-issues an identical read must not hit the database a
    # second time, and the reuse must be visible on the frame (#0182).
    async def scenario() -> tuple[list[dict[str, Any]], list[int], Any]:
        runtime, loads = _cache_runtime()
        ctx = SimpleNamespace(deps=runtime, tool_call_id=None)

        async def load(_session: Any) -> str:
            loads.append(1)
            return json.dumps({"accounts": []})

        for _ in range(3):
            await agent_tools_mod._read(
                ctx,  # type: ignore[arg-type]
                tool="list_accounts",
                args={},
                load=load,
            )
        frames: list[dict[str, Any]] = []
        while not runtime.outbox._queue.empty():
            frames.append(await runtime.outbox.get())
        return frames, loads, runtime

    frames, loads, runtime = asyncio.run(scenario())
    assert loads == [1], "the identical read reached the database more than once"
    results = [f for f in frames if f["type"] == "tool_result"]
    assert [f["reused"] for f in results] == [False, True, True]
    cached = next(iter(runtime.read_cache.values()))
    assert cached.tool == "list_accounts" and cached.reuse_count == 2


def test_differing_arguments_are_separate_reads() -> None:
    async def scenario() -> tuple[list[int], Any]:
        runtime, loads = _cache_runtime()
        ctx = SimpleNamespace(deps=runtime, tool_call_id=None)

        async def load(_session: Any) -> str:
            loads.append(1)
            return json.dumps({"rows": []})

        for sql in ("select 1", "select 2", "select 1"):
            await agent_tools_mod._read(
                ctx,  # type: ignore[arg-type]
                tool="query_financial_data",
                args={"sql": sql},
                load=load,
            )
        return loads, runtime

    loads, runtime = asyncio.run(scenario())
    assert len(loads) == 2
    assert len(runtime.read_cache) == 2


def test_memory_reads_are_never_cached() -> None:
    async def scenario() -> list[int]:
        runtime, loads = _cache_runtime()
        ctx = SimpleNamespace(deps=runtime, tool_call_id=None)

        async def load(_session: Any) -> str:
            loads.append(1)
            return json.dumps({"results": []})

        for tool in ("search_memories", "search_memories"):
            await agent_tools_mod._read(
                ctx,  # type: ignore[arg-type]
                tool=tool,
                args={"query": "gas"},
                load=load,
            )
        assert not runtime.read_cache
        return loads

    assert len(asyncio.run(scenario())) == 2


def _hosted_search(agent: Any) -> HostedWebSearch | None:
    """The hosted-search capability a build attached, if any (#0329)."""
    for tool in agent._cap_native_tools:
        owner = getattr(tool, "__self__", None)
        if isinstance(owner, HostedWebSearch):
            return owner
    return None


def _configured_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    configure_codex(monkeypatch)


def test_build_toolfree_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    _configured_settings(monkeypatch)
    agent = agent_mod.build_agent(tools_enabled=False)
    assert agent is not None
    assert agent_mod.has_tools(agent) is False
    assert agent_mod.no_forbidden_tools(agent) is True


def test_build_tools_registered_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    _configured_settings(monkeypatch)
    agent = agent_mod.build_agent(
        tools_enabled=True,
        search_enabled=True,
        compute_enabled=True,
        query_financial_data_enabled=True,
    )
    assert agent is not None
    tool_names = set(agent._function_toolset.tools.keys())
    # The Pyvisor build: every allowlisted tool except Pyodide's run tool and
    # view_image, which only a model that accepts images gets (#0416).
    assert tool_names == DATA_TOOL_ALLOWLIST - {"run_python", "view_image"}
    assert agent_mod.no_forbidden_tools(agent) is True
    assert agent.model_settings == {"parallel_tool_calls": False, "temperature": 0}


def test_hosted_search_attached_only_when_search_enabled(
    monkeypatch: pytest.MonkeyPatch, stored_settings: Any
) -> None:
    _configured_settings(monkeypatch)
    stored_settings(web_search_max_uses=4, web_search_live=True)
    on = agent_mod.build_agent(tools_enabled=True, search_enabled=True)
    off = agent_mod.build_agent(tools_enabled=True, search_enabled=False)
    assert on is not None and off is not None
    search = _hosted_search(on)
    assert search is not None
    # The stored bound and mode ride on the capability (#0329).
    assert (search.max_uses, search.live, search.gate) == (4, True, None)
    assert _hosted_search(off) is None
    # Search is not a function tool: the function tools are identical.
    assert set(on._function_toolset.tools) == set(off._function_toolset.tools)
    assert "web_search" not in on._function_toolset.tools
    assert agent_mod.no_forbidden_tools(on) is True


def test_a_chat_completions_provider_builds_without_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No hosted search on that wire API: the toggle is inert, never a failure."""
    (tmp_path / "config.toml").write_text(
        'model = "local"\nmodel_provider = "oss"\n', encoding="utf-8"
    )
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    agent = agent_mod.build_agent(tools_enabled=True, search_enabled=True)
    assert agent is not None
    assert _hosted_search(agent) is None


@pytest.mark.parametrize(
    ("query_enabled", "expected"), [(False, set()), (True, {"query_financial_data"})]
)
def test_sql_tool_registration_follows_setting(
    monkeypatch: pytest.MonkeyPatch, query_enabled: bool, expected: set[str]
) -> None:
    _configured_settings(monkeypatch)
    agent = agent_mod.build_agent(
        tools_enabled=True,
        query_financial_data_enabled=query_enabled,
    )
    assert agent is not None
    names = set(agent._function_toolset.tools)
    assert names.intersection({"query_financial_data"}) == expected


@pytest.mark.parametrize(("query_enabled", "has_sql"), [(False, False), (True, True)])
def test_data_prompt_composes_only_registered_read_capability(
    query_enabled: bool, has_sql: bool
) -> None:
    prompt = agent_mod.data_system_prompt(
        "base",
        query_financial_data_enabled=query_enabled,
    )
    assert ("query_financial_data tool" in prompt) is has_sql
    assert "Current local date:" in prompt
    assert "Local timezone:" in prompt


def test_sql_schema_and_limits_live_only_in_the_tool_contract() -> None:
    prompt = agent_mod.data_system_prompt("base", query_financial_data_enabled=True)
    contract = agent_tools_mod.query_financial_data.__doc__ or ""
    for text in (
        "latest_import_label_evidence",
        "frequency_label",
        "1,000 rows",
        "250,000 response bytes",
    ):
        assert text in contract
        assert text not in prompt
    assert "tool contract is the sole source" in prompt


def test_temporal_context_uses_stored_timezone_at_boundaries(
    stored_settings: Any,
) -> None:
    stored_settings(local_timezone="America/New_York")
    context = agent_mod.temporal_context(
        now=dt.datetime(2027, 1, 1, 4, 30, tzinfo=dt.UTC)
    )
    assert "Current local date: 2026-12-31" in context
    assert "Local timezone: America/New_York" in context
    assert "without calling a tool merely to discover the date" in context


def test_toolfree_master_switch_registers_no_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configured_settings(monkeypatch)
    agent = agent_mod.build_agent(
        tools_enabled=False,
        query_financial_data_enabled=True,
    )
    assert agent is not None
    assert agent_mod.has_tools(agent) is False


def test_web_search_is_not_a_function_tool() -> None:
    # The provider runs it (#0329); a function tool of that name would be a
    # second, unaudited search path.
    assert "web_search" not in DATA_TOOL_ALLOWLIST
    assert not hasattr(agent_tools_mod, "web_search")


def test_sandbox_capabilities_is_allowlisted() -> None:
    assert "sandbox_capabilities" in DATA_TOOL_ALLOWLIST


def test_sandbox_prompt_defers_runtime_facts_to_capabilities() -> None:
    prompt = agent_mod.CHAT_SYSTEM_PROMPT_DATA
    assert "sandbox_capabilities" not in prompt
    assert "run_bash_cmd" not in prompt
    assert "numpy" not in prompt and "pandas" not in prompt
    assert "#00" not in prompt
    assert "audit" not in prompt.casefold()


def test_shell_contract_is_language_neutral_and_hides_audit_mechanics() -> None:
    contract = agent_tools_mod.run_bash_cmd.__doc__ or ""
    assert "Decimal" not in contract
    assert "Python" not in contract and "numpy" not in contract
    assert "Audited" not in contract and 'kind="read"' not in contract


def test_data_prompt_policy_snapshot() -> None:
    """Pin the model-visible policy separately from tool execution contracts."""
    assert sha256(agent_mod.CHAT_SYSTEM_PROMPT_DATA.encode()).hexdigest() == (
        "b3209817a4d8e612dfa4b86dbfb7dba5f995d53fb15485cb60ff67155f766640"
    )


def test_brevity_governs_the_answer_not_the_work() -> None:
    # A brevity instruction that reads as "do less" costs analysis, not words:
    # adding one dropped sandbox selection on this corpus from 9/9 repeats to
    # 4/9 and tool calls from 7-8 to 5-6 (#0231).
    prompt = agent_mod.CHAT_SYSTEM_PROMPT_DATA
    assert "governs what you write, never what you do" in prompt
    assert "never a reason to run fewer tools" in prompt
    # The scope statement is protected the same way: it is part of the result.
    assert "the accounts and the date span — in one line" in prompt


def test_data_prompt_allows_financial_search_context_but_excludes_pii() -> None:
    # The hosted search has no description of the app's to carry the query
    # contract, so the persona states it (#0329).
    prompt = agent_mod.CHAT_SYSTEM_PROMPT_DATA
    for allowed in (
        "amounts, dates",
        "payee and statement descriptions",
        "merchant-identifying card details",
        "inferred locations",
        "travel context",
    ):
        assert allowed in prompt
    for excluded in (
        "email addresses",
        "home/work addresses",
        "account/card/routing numbers",
        "credentials, and secrets",
    ):
        assert excluded in prompt


def test_data_prompt_keeps_financial_derivations_authoritative() -> None:
    prompt = agent_mod.CHAT_SYSTEM_PROMPT_DATA
    assert "authoritative" in prompt
    assert "exact decimal arithmetic" in prompt
    assert "reconcile totals" in prompt


def test_data_prompt_has_no_specialized_analysis_workflow() -> None:
    prompt = agent_mod.CHAT_SYSTEM_PROMPT_DATA
    for policy in (
        "search_ledger",
        "source-artifact manifest",
        "finalize_ledger_analysis",
        "accept_analysis_result",
        "accepted canonical summary",
        "semantic category",
    ):
        assert policy not in prompt


def test_analysis_read_tools_expose_stable_return_contracts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configured_settings(monkeypatch)
    agent = agent_mod.build_agent(tools_enabled=True, compute_enabled=True)
    assert agent is not None
    expected = {
        "list_accounts": "account summaries",
        "get_account": "account summary",
        "list_recurring": "input file path",
        "read_forecast": "input file",
        "list_labels": "labels",
    }
    for name, term in expected.items():
        schema = agent._function_toolset.tools[name].function_schema.return_schema
        assert schema is not None and term in schema["description"]


def test_analysis_read_tools_describe_parameters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configured_settings(monkeypatch)
    agent = agent_mod.build_agent(
        tools_enabled=True, compute_enabled=True, query_financial_data_enabled=True
    )
    assert agent is not None
    expected = {
        "get_account": {"account_id"},
        "list_recurring": {"kind"},
        "read_forecast": {"start", "end", "account_ids"},
        "list_labels": {"q"},
        "query_financial_data": {"sql"},
    }
    for name, parameter_names in expected.items():
        properties = agent._function_toolset.tools[name].function_schema.json_schema[
            "properties"
        ]
        assert parameter_names <= properties.keys()
        assert all(properties[param].get("description") for param in parameter_names)


def test_every_non_sandbox_tool_exposes_a_return_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configured_settings(monkeypatch)
    agent = agent_mod.build_agent(
        tools_enabled=True,
        search_enabled=True,
        compute_enabled=True,
        query_financial_data_enabled=True,
    )
    assert agent is not None
    sandbox_tools = {
        "sandbox_capabilities",
        "list_dir",
        "read_file",
        "write_file",
        "run_bash_cmd",
    }
    for name in set(agent._function_toolset.tools) - sandbox_tools:
        schema = agent._function_toolset.tools[name].function_schema.return_schema
        assert schema is not None
        assert schema.get("description")


def test_every_non_sandbox_tool_parameter_is_described(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configured_settings(monkeypatch)
    agent = agent_mod.build_agent(
        tools_enabled=True,
        search_enabled=True,
        compute_enabled=True,
        query_financial_data_enabled=True,
    )
    assert agent is not None
    sandbox_tools = {
        "sandbox_capabilities",
        "list_dir",
        "read_file",
        "write_file",
        "run_bash_cmd",
    }
    for name in set(agent._function_toolset.tools) - sandbox_tools:
        properties = agent._function_toolset.tools[
            name
        ].function_schema.json_schema.get("properties", {})
        assert all(schema.get("description") for schema in properties.values())


def test_batch_assignment_schema_describes_nested_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configured_settings(monkeypatch)
    agent = agent_mod.build_agent(tools_enabled=True)
    assert agent is not None
    schema = agent._function_toolset.tools[
        "set_labels_batch"
    ].function_schema.json_schema
    assignment = schema["$defs"]["LabelAssignment"]["properties"]
    assert all(value.get("description") for value in assignment.values())


def test_ledger_search_is_not_an_agent_tool() -> None:
    assert "search_ledger" not in DATA_TOOL_ALLOWLIST


def test_batch_label_tools_are_allowlisted() -> None:
    # The batch label tools must be allowlisted so a data-capable build registers
    # them without tripping the fail-closed guard.
    assert "create_labels" in DATA_TOOL_ALLOWLIST
    assert "set_labels_batch" in DATA_TOOL_ALLOWLIST
    # One label per target: there are no additive/subtractive label tools (#0304).
    assert not {
        name for name in DATA_TOOL_ALLOWLIST if name.startswith(("add_", "remove_"))
    }
    assert not {
        name for name in tool_safety.WRITE_TOOLS if name.startswith(("add_", "remove_"))
    }


def test_memory_tools_are_not_allowlisted() -> None:
    assert not ({"remember", "search_memories"} & DATA_TOOL_ALLOWLIST)


@pytest.mark.parametrize("tools_enabled", [False, True])
@pytest.mark.parametrize("write_tools_enabled", [False, True])
@pytest.mark.parametrize("compute_enabled", [False, True])
@pytest.mark.parametrize("query_enabled", [False, True])
@pytest.mark.parametrize("search_enabled", [False, True])
def test_memory_tools_absent_from_every_build(
    monkeypatch,
    tools_enabled,
    write_tools_enabled,
    compute_enabled,
    query_enabled,
    search_enabled,
) -> None:
    _configured_settings(monkeypatch)
    agent = agent_mod.build_agent(
        tools_enabled=tools_enabled,
        search_enabled=search_enabled,
        compute_enabled=compute_enabled,
        query_financial_data_enabled=query_enabled,
        write_tools_enabled=write_tools_enabled,
    )
    assert agent is not None
    assert not ({"remember", "search_memories"} & set(agent._function_toolset.tools))
    prompt = "".join(agent._system_prompts)
    assert "approved playbooks supplied for this request" in prompt
    assert "Never claim a memory was stored" in prompt


@pytest.mark.parametrize(
    "tool", [agent_tools_mod.remember, agent_tools_mod.search_memories]
)
def test_build_fails_closed_if_a_memory_tool_is_registered(monkeypatch, tool) -> None:
    _configured_settings(monkeypatch)
    real_register = agent_tools_mod.register_data_tools

    def sabotaged(agent, **kwargs):
        real_register(agent, **kwargs)
        agent.tool(tool)
        return agent

    monkeypatch.setattr(agent_tools_mod, "register_data_tools", sabotaged)
    with pytest.raises(agent_mod.ForbiddenToolError):
        agent_mod.build_agent(tools_enabled=True)


def test_batch_label_tools_registered_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configured_settings(monkeypatch)
    agent = agent_mod.build_agent(tools_enabled=True)
    assert agent is not None
    tools = set(agent._function_toolset.tools.keys())
    assert {
        "create_labels",
        "set_labels_batch",
    } <= tools


def test_build_unconfigured_returns_none_with_tools_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # AC.9: no Codex profile -> None regardless of tools_enabled -> 503.
    assert agent_mod.build_agent(tools_enabled=True) is None
    assert agent_mod.build_agent(tools_enabled=False) is None


def test_no_forbidden_tools_guard_rejects_allowlist_violation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configured_settings(monkeypatch)
    agent = agent_mod.build_agent(tools_enabled=True)
    assert agent is not None

    @agent.tool_plain
    def _fetch_url(url: str) -> str:  # a network-esque tool — must be rejected
        return url

    assert agent_mod.no_forbidden_tools(agent) is False


def test_build_fails_closed_on_forbidden_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    _configured_settings(monkeypatch)

    real_register = agent_tools_mod.register_data_tools

    def _sabotaged(
        agent,
        *,
        compute_enabled: bool = False,
        sandbox_backend: str | None = None,
        query_financial_data_enabled: bool = True,
        write_tools_enabled: bool = True,
    ):
        real_register(
            agent,
            compute_enabled=compute_enabled,
            sandbox_backend=sandbox_backend,
            query_financial_data_enabled=query_financial_data_enabled,
            write_tools_enabled=write_tools_enabled,
        )

        @agent.tool_plain
        def _exec(cmd: str) -> str:  # an exec tool — impossible in the allowlist
            return cmd

        return agent

    monkeypatch.setattr(agent_tools_mod, "register_data_tools", _sabotaged)
    with pytest.raises(agent_mod.ForbiddenToolError):
        agent_mod.build_agent(tools_enabled=True)


def test_no_forbidden_tools_true_on_toolfree(monkeypatch: pytest.MonkeyPatch) -> None:
    _configured_settings(monkeypatch)
    agent = agent_mod.build_agent(tools_enabled=False)
    assert agent is not None
    assert agent_mod.no_forbidden_tools(agent) is True


# ---- run_agent_response deps + tools_enabled (AC.2) -------------------------


class _DepsRecordingAgent:
    """Fake agent recording whether deps reached run_stream, and streaming."""

    def __init__(self) -> None:
        self.captured: dict = {}

    def run_stream(self, prompt, *, message_history=None, deps=None):
        self.captured["prompt"] = prompt
        self.captured["deps"] = deps
        chunks = ["a", "b"]

        class _Result:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc) -> bool:
                return False

            async def _gen(self):
                for chunk in chunks:
                    yield chunk

            def stream_text(self, *, delta: bool = True):
                async def _gen():
                    for chunk in chunks:
                        yield chunk if delta else chunk

                return _gen()

        return _Result()


def test_run_agent_response_deps_accepted() -> None:
    agent = _DepsRecordingAgent()
    seen: dict = {}

    def factory(tools_enabled: bool):
        seen["tools_enabled"] = tools_enabled
        return agent

    runtime = ChatRuntime(
        agent_factory=factory,
    )
    deps = object()
    session = ChatSession(id=1, title=None, search_enabled=False, tools_enabled=True)
    events = asyncio.run(
        _collect(run_agent_response(session, [], "hi", runtime, deps=deps))
    )
    assert seen["tools_enabled"] is True
    assert agent.captured["deps"] is deps
    assert agent.captured["prompt"] == "hi"
    assert [e["type"] for e in events] == ["token", "token", "done"]


async def _collect(agen):
    return [e async for e in agen]


def test_legacy_zero_arg_factory_still_works() -> None:
    # A pre-data-tools seam `lambda: agent` must keep working (AC.1).
    agent = _DepsRecordingAgent()
    runtime = ChatRuntime(
        agent_factory=lambda: agent,
    )
    session = ChatSession(id=1, title=None, search_enabled=False, tools_enabled=False)
    events = asyncio.run(_collect(run_agent_response(session, [], "hi", runtime)))
    assert [e["type"] for e in events] == ["token", "token", "done"]


def test_tool_assess_write_exposed() -> None:
    # Ensures the write-tool allowlist shares the safety gate's write set.
    assert {
        "create_ledger_entry",
        "update_ledger_entry",
        "delete_ledger_entry",
        "create_recurring",
        "update_recurring",
        "enter_recurring",
        "skip_recurring",
        "set_occurrence_amounts",
        "soft_delete_recurring",
        "create_payee",
        "create_label",
        "delete_label",
        "create_labels",
        "set_labels_batch",
        "remember",
    } == tool_safety.WRITE_TOOLS


# ---- approval broker (AC.4) ---------------------------------------------------


async def test_broker_approve_resolves_decision() -> None:
    broker = PendingApprovalBroker(timeout_seconds=60)
    grant_id = broker.new_grant_id()
    proposal = ApprovalProposal(
        grant_id=grant_id, tool="create_ledger_entry", description="x"
    )
    broker.register(grant_id, proposal)
    assert broker.resolve(grant_id, "approved") is True
    assert await broker.await_decision(grant_id) == "approved"


async def test_broker_deny_resolves_decision() -> None:
    broker = PendingApprovalBroker(timeout_seconds=60)
    grant_id = broker.new_grant_id()
    broker.register(
        grant_id, ApprovalProposal(grant_id=grant_id, tool="t", description="x")
    )
    assert broker.resolve(grant_id, "denied") is True
    assert await broker.await_decision(grant_id) == "denied"


async def test_broker_timeout_resolves_timeout_and_pops() -> None:
    broker = PendingApprovalBroker(timeout_seconds=0.01)
    grant_id = broker.new_grant_id()
    broker.register(
        grant_id, ApprovalProposal(grant_id=grant_id, tool="t", description="x")
    )
    assert await broker.await_decision(grant_id) == "timeout"
    # Unknown/after-resolution resolve returns False.
    assert broker.resolve(grant_id, "approved") is False
    assert await broker.await_decision(grant_id) == "timeout"


async def test_broker_unknown_grant_resolves_false() -> None:
    broker = PendingApprovalBroker(timeout_seconds=60)
    assert broker.resolve("missing", "approved") is False


async def test_broker_validates_selective_approval_tokens() -> None:
    broker = PendingApprovalBroker(timeout_seconds=60)
    grant_id = broker.new_grant_id()
    broker.register(
        grant_id,
        ApprovalProposal(
            grant_id=grant_id,
            tool="set_labels_batch",
            description="labels",
            selection_ids=frozenset({"row-a", "row-b"}),
        ),
    )
    assert broker.resolve(grant_id, "approved", selection_ids=["unknown"]) is False
    assert (
        broker.resolve(grant_id, "approved", selection_ids=["row-a", "row-a"]) is False
    )
    assert broker.resolve(grant_id, "approved", selection_ids=[]) is False
    assert broker.resolve(grant_id, "approved", selection_ids=["row-b"]) is True
    decision = await broker.await_decision(grant_id)
    assert decision.decision == "approved"  # type: ignore[union-attr]
    assert decision.selection_ids == ("row-b",)  # type: ignore[union-attr]


async def test_broker_no_timeout_approve_whenever() -> None:
    """timeout_seconds=None ("approve whenever") waits for an explicit decision
    instead of expiring, so a write can be approved long after the request."""
    broker = PendingApprovalBroker(timeout_seconds=None)
    grant_id = broker.new_grant_id()
    broker.register(
        grant_id, ApprovalProposal(grant_id=grant_id, tool="t", description="x")
    )

    async def decide_later() -> None:
        # Approve well after any plausible expiry window; with no timeout the
        # await_decision below must still see it as approved, not "timeout".
        await asyncio.sleep(0.02)
        assert broker.resolve(grant_id, "approved") is True

    awaiter = asyncio.ensure_future(broker.await_decision(grant_id))
    decider = asyncio.ensure_future(decide_later())
    decision = await awaiter
    await decider
    assert decision == "approved"
    # Resolved grants are popped so an orphan cannot leak.
    assert await broker.await_decision(grant_id) == "timeout"


def test_broker_get_proposal() -> None:
    async def _run() -> None:
        broker = PendingApprovalBroker(timeout_seconds=60)
        grant_id = broker.new_grant_id()
        broker.register(
            grant_id, ApprovalProposal(grant_id=grant_id, tool="t", description="d")
        )
        assert broker.get_proposal(grant_id) is not None
        assert broker.get_proposal("nope") is None

    asyncio.run(_run())


# ---- safety judge parsing (structured proposal only) -------------------------


def _judge_model(reply: str) -> FunctionModel:
    """A model that answers every judge prompt with ``reply``."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(reply)])

    return FunctionModel(respond)


def _proposal() -> ApprovalProposal:
    return ApprovalProposal(
        grant_id="g",
        tool="create_ledger_entry",
        description="entry 10.00",
        safety_verdict="allow",
    )


async def test_judge_parses_safe() -> None:
    verdict = await judge.judge_write(_proposal(), model=_judge_model("safe"))
    assert verdict.value == "safe"


async def test_judge_parses_unclear_lowercased() -> None:
    verdict = await judge.judge_write(_proposal(), model=_judge_model(" UNCLEAR\n"))
    assert verdict.value == "unclear"


async def test_judge_sees_only_the_structured_proposal() -> None:
    seen: list[str] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.extend(
            str(part.content)
            for message in messages
            for part in message.parts
            if isinstance(part, UserPromptPart)
        )
        return ModelResponse(parts=[TextPart("safe")])

    await judge.judge_write(_proposal(), model=FunctionModel(respond))
    assert seen == [judge.build_judge_prompt(_proposal())]


async def test_judge_provider_failure_raises() -> None:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise RuntimeError("upstream down")

    with pytest.raises(JudgeError):
        await judge.judge_write(_proposal(), model=FunctionModel(respond))


async def test_judge_bad_verdict_raises() -> None:
    with pytest.raises(JudgeError):
        await judge.judge_write(_proposal(), model=_judge_model("maybe"))


async def test_judge_without_a_codex_profile_raises() -> None:
    # conftest's CODEX_HOME is empty, so the seam has no model to give it.
    with pytest.raises(JudgeError):
        await judge.judge_write(_proposal())


# ---- event_stream deps seam (feature #0070 / AC.7) ---------------------------


def test_build_data_deps_threads_unique_pyvisor_session_id() -> None:
    # AC.7(a): the injectable seam lets a test assert the exact compute session
    # id threaded into ChatDataRuntime.pyvisor_session_id — here the override.
    from app.api.chat import _build_data_deps
    from app.tool_runtime import Outbox

    class _Settings:
        pyvisor_base_url = "https://pyvisor.test"
        pyvisor_poll_timeout_seconds = 120.0

    class _Approvals:
        pass

    cs = ChatSession(
        id=7,
        title="t",
        uid=uuid.uuid4(),
        search_enabled=False,
        tools_enabled=True,
    )
    outbox = Outbox()
    fake = object()

    deps = _build_data_deps(
        cs,
        settings_=_Settings(),
        outbox=outbox,
        approvals=_Approvals(),  # type: ignore[arg-type]
        audit=None,  # type: ignore[arg-type]
        compute_client_factory=lambda s: fake,
        pyvisor_session_id_override="chat-override",
    )
    assert deps.pyvisor_session_id == "chat-override"
    assert deps.compute_client is fake
    assert deps.compute_enabled is True


def test_build_data_deps_defaults_to_compute_session_id_of_uid() -> None:
    # AC.7(b): with no override, the deps default to compute_session_id(uid).
    from app.api.chat import _build_data_deps
    from app.pyvisor_client import compute_session_id
    from app.tool_runtime import Outbox

    class _Settings:
        pyvisor_base_url = "https://pyvisor.test"
        pyvisor_poll_timeout_seconds = 120.0

    class _Approvals:
        pass

    cs = ChatSession(
        id=9,
        title="t",
        uid=uuid.uuid4(),
        search_enabled=False,
        tools_enabled=True,
    )
    deps = _build_data_deps(
        cs,
        settings_=_Settings(),
        outbox=Outbox(),
        approvals=_Approvals(),  # type: ignore[arg-type]
        audit=None,  # type: ignore[arg-type]
    )
    assert deps.pyvisor_session_id == compute_session_id(cs.uid)


async def test_query_financial_data_returns_recoverable_query_error() -> None:
    """An invalid query returns an error the agent can recover from."""
    from contextlib import asynccontextmanager

    from app.agent_tools import query_financial_data
    from app.sql_query import FinancialQueryError
    from app.tool_runtime import ChatDataRuntime, Outbox

    async def failing_query(_settings: Any, statement: str) -> str:
        raise FinancialQueryError("column 'label_names' does not exist")

    @asynccontextmanager
    async def session_factory():
        yield None

    class _Audit:
        async def record_start(self, **_kwargs: Any) -> int:
            return 1

        async def record_decision(self, *_args: Any, **_kwargs: Any) -> None:
            return None

    deps = ChatDataRuntime(
        session_factory=session_factory,
        settings=SimpleNamespace(),
        session_id=1,
        approvals=None,  # type: ignore[arg-type]
        outbox=Outbox(),
        audit=_Audit(),
        financial_query=failing_query,
    )
    ctx = SimpleNamespace(deps=deps)

    failed = json.loads(await query_financial_data(ctx, sql="SELECT label_names"))
    assert "error" in failed
    assert "label_names" in failed["error"]


async def test_query_financial_data_has_no_analysis_mode_ceiling() -> None:
    """General chat can perform more than the retired five-query ceiling."""
    from contextlib import asynccontextmanager

    from app.agent_tools import query_financial_data
    from app.tool_runtime import ChatDataRuntime, Outbox

    seen: list[str] = []

    async def fake_query(_settings: Any, statement: str) -> str:
        seen.append(statement)
        return json.dumps({"rows": [], "row_count": 0, "complete": True})

    @asynccontextmanager
    async def session_factory():
        yield None

    class _Audit:
        async def record_start(self, **_kwargs: Any) -> int:
            return 1

        async def record_decision(self, *_args: Any, **_kwargs: Any) -> None:
            return None

    deps = ChatDataRuntime(
        session_factory=session_factory,
        settings=SimpleNamespace(),
        session_id=1,
        approvals=None,  # type: ignore[arg-type]
        outbox=Outbox(),
        audit=_Audit(),
        financial_query=fake_query,
    )
    ctx = SimpleNamespace(deps=deps)

    for index in range(6):
        statement = f"SELECT {index} AS value"
        result = json.loads(await query_financial_data(ctx, sql=statement))
        assert result["rows"] == []
        assert "budget_exhausted" not in result
    assert len(seen) == 6
