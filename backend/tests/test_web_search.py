"""The provider's hosted web search (#0329). No test reaches the network."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import fake_responses
import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import NativeToolCallPart, NativeToolReturnPart

from app import llm, web_search
from app.codex_profile import ResolvedProvider
from app.web_search import HostedWebSearch


def _provider(**overrides: Any) -> ResolvedProvider:
    values: dict[str, Any] = {
        "provider_id": "openai",
        "provider_name": "OpenAI",
        "auth_mode": "chatgpt",
        "base_url": "https://chatgpt.example/backend-api/codex",
        "wire_api": "responses",
        "model": "gpt-test-model",
        "reasoning_effort": None,
        "credential": "access-token",
        "account_id": "acct-1",
    }
    values.update(overrides)
    return ResolvedProvider(**values)


def test_a_responses_provider_can_search() -> None:
    assert web_search.unavailable_reason(_provider()) is None


def test_a_chat_completions_provider_says_why_it_cannot() -> None:
    reason = web_search.unavailable_reason(
        _provider(provider_name="Open Source", wire_api="chat")
    )
    assert reason is not None
    assert "Chat Completions" in reason and "'Open Source'" in reason


def test_no_profile_is_not_a_search_problem() -> None:
    # conftest's CODEX_HOME is empty: chat itself reports that, not search.
    assert web_search.unavailable_reason() is None


def test_a_search_call_records_its_query_domains_and_status() -> None:
    call = NativeToolCallPart(
        tool_name="web_search",
        tool_call_id="ws_1",
        args={"type": "search", "query": "acme", "queries": ["acme", "acme hq"]},
    )
    result = NativeToolReturnPart(
        tool_name="web_search",
        tool_call_id="ws_1",
        content={
            "status": "completed",
            "sources": [
                {"type": "url", "url": "https://www.acme.example/about"},
                {"type": "url", "url": "https://news.example/acme"},
                {"type": "api", "name": "oai-weather"},
            ],
        },
    )
    args, status = web_search.call_record(call, result)
    assert args == {
        "type": "search",
        "query": "acme",
        "queries": ["acme", "acme hq"],
        "domains": ["news.example", "www.acme.example"],
    }
    assert status == "completed"


def test_an_open_page_call_records_its_domain() -> None:
    call = NativeToolCallPart(
        tool_name="web_search",
        tool_call_id="ws_2",
        args={"type": "open_page", "url": "https://shop.example/item?id=1"},
    )
    args, status = web_search.call_record(call, None)
    assert args == {
        "type": "open_page",
        "url": "https://shop.example/item?id=1",
        "domains": ["shop.example"],
    }
    assert status == "unknown"


class _Audit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def record_start(self, **row: Any) -> int:
        self.rows.append(row)
        return len(self.rows)

    async def record_outcome(self, call_id: int, **outcome: Any) -> None:
        self.rows[call_id - 1].update(outcome)


def _runtime(**overrides: Any) -> SimpleNamespace:
    frames: list[dict[str, Any]] = []

    async def emit(frame: dict[str, Any]) -> None:
        frames.append(frame)

    values: dict[str, Any] = {
        "web_search_calls": 0,
        "web_page_reads": 0,
        "audit": _Audit(),
        "emit": emit,
        "frames": frames,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.filterwarnings("ignore:Sampling parameters")
async def test_a_chatgpt_request_carries_the_tool_codex_sends() -> None:
    """The ChatGPT body adapter leaves the hosted tool as it is (#0329)."""
    seen: list[httpx2.Request] = []
    transport = fake_responses.transport(
        [fake_responses.search_call("acme"), fake_responses.message("found it")],
        seen=seen,
    )
    model = llm.model_for(_provider(), "gpt-test-model", transport=transport)
    runtime = _runtime()
    agent: Agent[Any, str] = Agent(
        model, capabilities=[HostedWebSearch(max_uses=2, live=False)]
    )
    result = await agent.run("hi", deps=runtime)

    assert result.output == "found it"
    body = json.loads(seen[0].content)
    assert seen[0].url.path == "/backend-api/codex/responses"
    assert [t for t in body["tools"] if t["type"] == "web_search"] == [
        {
            "type": "web_search",
            "search_context_size": "medium",
            "external_web_access": False,
        }
    ]
    assert body["store"] is False
    assert "web_search_call.action.sources" in body["include"]
    # The call is counted, audited, and streamed.
    assert runtime.web_search_calls == 1
    assert runtime.audit.rows == [
        {
            "tool_name": "web_search",
            "args": {"type": "search", "query": "acme"},
            "kind": "search",
            "safety_verdict": "allow",
            "terminal_status": "succeeded",
            "error_code": None,
        }
    ]
    assert [(f["type"], f.get("ok")) for f in runtime.frames] == [
        ("tool", None),
        ("tool_result", True),
    ]


@pytest.mark.filterwarnings("ignore:Sampling parameters")
async def test_an_explicit_gate_can_withhold_search() -> None:
    seen: list[httpx2.Request] = []
    transport = fake_responses.transport(
        [fake_responses.message("no search")], seen=seen
    )
    model = llm.model_for(_provider(), "m", transport=transport)
    agent: Agent[Any, str] = Agent(
        model,
        capabilities=[
            HostedWebSearch(max_uses=2, live=True, gate=lambda runtime: False)
        ],
    )
    await agent.run("hi", deps=_runtime())
    body = json.loads(seen[0].content)
    assert not [t for t in body.get("tools", []) if t["type"] == "web_search"]


@pytest.mark.filterwarnings("ignore:Sampling parameters")
async def test_mixed_hosted_steps_count_searches_apart_from_page_reads() -> None:
    seen = []
    steps = [
        fake_responses.search_call("python decimal", "ws_search"),
        {
            "id": "ws_open",
            "type": "web_search_call",
            "status": "completed",
            "action": {
                "type": "open_page",
                "url": "https://docs.python.org/3/library/decimal.html",
            },
        },
        {
            "id": "ws_find",
            "type": "web_search_call",
            "status": "completed",
            "action": {
                "type": "find_in_page",
                "url": "https://docs.python.org/3/library/decimal.html",
                "pattern": "Decimal",
            },
        },
        fake_responses.message("found it"),
    ]
    model = llm.model_for(
        _provider(), "m", transport=fake_responses.transport(steps, seen=seen)
    )
    runtime = _runtime()
    capability = HostedWebSearch(
        max_uses=2, live=False, gate=lambda runtime: runtime.web_search_calls < 2
    )
    agent = Agent(model, capabilities=[capability])
    await agent.run("hi", deps=runtime)
    assert runtime.web_search_calls == 1
    assert runtime.web_page_reads == 2
    assert runtime.web_search_calls == 1
    assert runtime.web_search_calls < 2
    assert [row["kind"] for row in runtime.audit.rows] == [
        "search",
        "page_read",
        "page_read",
    ]
    assert [frame["kind"] for frame in runtime.frames] == [
        "search",
        "search",
        "page_read",
        "page_read",
        "page_read",
        "page_read",
    ]
    ctx = SimpleNamespace(deps=runtime)
    assert capability._tool(ctx) is not None
    runtime.web_search_calls = 2
    assert capability._tool(ctx) is None
