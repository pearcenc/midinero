"""The model seam builds every model from the Codex profile (#0326)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIResponsesModel

from app import llm
from app.codex_profile import ResolvedProvider


def _provider(**overrides: Any) -> ResolvedProvider:
    values: dict[str, Any] = {
        "provider_id": "openai",
        "provider_name": "OpenAI",
        "auth_mode": "api_key",
        "base_url": "https://api.openai.com/v1",
        "wire_api": "responses",
        "model": "gpt-5.1",
        "reasoning_effort": None,
        "credential": "sk-test",
    }
    values.update(overrides)
    return ResolvedProvider(**values)


CHATGPT = _provider(
    auth_mode="chatgpt",
    base_url="https://chatgpt.com/backend-api/codex",
    credential="access-token",
    account_id="acct-1",
    reasoning_effort="medium",
)


def test_api_key_mode_is_a_responses_model_on_the_profile_url() -> None:
    model = llm.model_for(_provider(reasoning_effort="high"), "gpt-5.1")
    assert isinstance(model, OpenAIResponsesModel)
    assert str(model.client.base_url).rstrip("/") == "https://api.openai.com/v1"
    assert model.settings is not None
    assert model.settings.get("openai_reasoning_effort") == "high"
    assert "openai_store" not in model.settings


def test_the_chat_wire_api_is_a_chat_completions_model() -> None:
    model = llm.model_for(
        _provider(wire_api="chat", reasoning_effort="low"), "local-model"
    )
    assert isinstance(model, OpenAIChatModel)
    assert model.settings is not None
    assert model.settings.get("openai_reasoning_effort") == "low"


def test_chatgpt_mode_stores_nothing_and_streams() -> None:
    model = llm.model_for(CHATGPT, "gpt-5.1-codex")
    assert isinstance(model, llm.StreamOnlyResponsesModel)
    assert model.settings is not None
    assert model.settings.get("openai_store") is False
    assert model.settings.get("openai_send_reasoning_ids") is False


def test_adapt_chatgpt_body_hoists_instructions_and_drops_sampling() -> None:
    body = {
        "model": "m",
        "input": [
            {"role": "system", "content": "Be terse."},
            {"role": "developer", "content": [{"type": "input_text", "text": "Dev."}]},
            {"role": "user", "content": "hi"},
        ],
        "temperature": 0,
        "max_output_tokens": 10,
        "store": True,
    }
    adapted = llm.adapt_chatgpt_body(body)
    assert adapted["instructions"] == "Be terse.\n\nDev."
    assert adapted["input"] == [{"role": "user", "content": "hi"}]
    assert adapted["store"] is False
    assert adapted["stream"] is True
    assert "temperature" not in adapted and "max_output_tokens" not in adapted


def test_adapt_chatgpt_body_always_sends_instructions() -> None:
    assert llm.adapt_chatgpt_body({"input": "hi"})["instructions"] == ""
    kept = llm.adapt_chatgpt_body({"input": [], "instructions": "Own."})
    assert kept["instructions"] == "Own."


def _sse(*events: dict[str, Any]) -> bytes:
    return b"".join(
        f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events
    )


_MESSAGE = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "status": "completed",
    "content": [{"type": "output_text", "text": "safe", "annotations": []}],
}
_RESPONSE = {
    "id": "resp_1",
    "object": "response",
    "created_at": 0,
    "model": "gpt-5.1-codex",
    "parallel_tool_calls": True,
    "tool_choice": "auto",
    "tools": [],
}
_STREAM = _sse(
    {
        "type": "response.created",
        "sequence_number": 0,
        "response": {**_RESPONSE, "status": "in_progress", "output": []},
    },
    {
        "type": "response.output_item.added",
        "sequence_number": 1,
        "output_index": 0,
        "item": {**_MESSAGE, "status": "in_progress", "content": []},
    },
    {
        "type": "response.output_text.delta",
        "sequence_number": 2,
        "item_id": "msg_1",
        "output_index": 0,
        "content_index": 0,
        "delta": "safe",
        "logprobs": [],
    },
    {
        "type": "response.output_item.done",
        "sequence_number": 3,
        "output_index": 0,
        "item": _MESSAGE,
    },
    {
        "type": "response.completed",
        "sequence_number": 4,
        "response": {
            **_RESPONSE,
            "status": "completed",
            "output": [_MESSAGE],
            "usage": {
                "input_tokens": 10,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens": 1,
                "output_tokens_details": {"reasoning_tokens": 0},
                "total_tokens": 11,
            },
        },
    },
)


@pytest.mark.filterwarnings("ignore:Sampling parameters")
async def test_a_chatgpt_run_sends_what_the_codex_backend_expects() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=_STREAM
        )

    model = llm.model_for(
        CHATGPT, "gpt-5.1-codex", transport=httpx2.MockTransport(handler)
    )
    agent: Agent[None, str] = Agent(
        model, system_prompt="Be terse.", model_settings={"temperature": 0}
    )
    # Agent.run asks for a whole response; the backend only streams.
    result = await agent.run("hi")
    assert result.output == "safe"

    [request] = seen
    assert str(request.url) == "https://chatgpt.com/backend-api/codex/responses"
    assert request.headers["authorization"] == "Bearer access-token"
    assert request.headers["chatgpt-account-id"] == "acct-1"
    body = json.loads(request.content)
    assert body["instructions"] == "Be terse."
    assert all(item.get("role") != "system" for item in body["input"])
    assert body["store"] is False
    assert body["stream"] is True
    assert body["reasoning"]["effort"] == "medium"
    assert "temperature" not in body


def test_build_model_is_none_without_a_profile() -> None:
    assert llm.build_model() is None
    assert "no Codex profile" in (llm.unavailable_reason() or "")


def test_build_model_uses_the_built_in_default_on_openai(
    codex_configured: Path,
) -> None:
    # The built-in provider sends the program's default, not the profile's (#0330).
    model = llm.build_model()
    assert model is not None and model.model_name == llm.BUILT_IN_ROUTES["chat"].model
    assert llm.unavailable_reason() is None
    assert llm.build_model("route/Override").model_name == "route/Override"  # type: ignore[union-attr]


def test_a_profile_without_a_model_needs_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored_settings: Any
) -> None:
    (tmp_path / "auth.json").write_text('{"OPENAI_API_KEY": "sk"}', encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(
        'model_provider = "oss"\n[model_providers.oss]\nname = "OSS"\n'
        'base_url = "http://localhost:1/v1"\n',
        encoding="utf-8",
    )
    assert llm.build_model() is None
    assert llm.unavailable_reason() == llm.NO_MODEL
    assert llm.not_configured_detail() == f"AI chat is not configured: {llm.NO_MODEL}."
    stored_settings(chat_model="chosen/Model")
    assert llm.chat_model_name() == "chosen/Model"
    assert llm.unavailable_reason() is None


def test_an_empty_route_sends_the_built_in_default_on_openai(
    stored_settings: Any,
) -> None:
    provider = _provider(model="profile-model", reasoning_effort="medium")
    assert llm.route_for("chat", provider) == llm.BUILT_IN_ROUTES["chat"]
    stored_settings(chat_model="chat-m", chat_reasoning_effort="high")
    assert llm.route_for("chat", provider) == llm.Route("chat-m", "high")
    # An empty half is the route's own default.
    stored_settings(chat_model="chat-m", chat_reasoning_effort="")
    default = llm.BUILT_IN_ROUTES["chat"].reasoning_effort
    assert llm.route_for("chat", provider) == llm.Route("chat-m", default)


def test_another_provider_defaults_to_the_profile(stored_settings: Any) -> None:
    provider = _provider(
        provider_id="oss", model="profile-model", reasoning_effort="medium"
    )
    assert llm.route_for("chat", provider) == llm.Route("profile-model", "medium")
    stored_settings(chat_model="chat-m")
    assert llm.route_for("chat", provider) == llm.Route("chat-m", "medium")


def test_build_model_sends_the_routes_own_effort(
    codex_configured: Path, stored_settings: Any
) -> None:
    stored_settings(chat_model="fast-m", chat_reasoning_effort="low")
    chat = llm.build_model(role="chat")
    assert chat is not None and chat.model_name == "fast-m"
    assert chat.settings is not None
    assert chat.settings.get("openai_reasoning_effort") == "low"
    stored_settings(chat_reasoning_effort="high")
    chat = llm.build_model(role="chat")
    assert chat is not None and chat.settings is not None
    assert chat.settings.get("openai_reasoning_effort") == "high"


class _HTTPError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"status {status_code}")
        self.status_code = status_code


def test_a_rejected_chatgpt_sign_in_says_run_codex_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        llm, "resolve", lambda: llm.codex_profile.Resolution(provider=CHATGPT)
    )
    detail = llm.model_error_detail(_HTTPError(401))
    assert "codex login" in detail
    assert "HTTP 401" in detail


def test_a_rejected_api_key_names_the_status(codex_configured: Path) -> None:
    detail = llm.model_error_detail(_HTTPError(403))
    assert detail == "The model provider rejected the Codex credential (HTTP 403)."


def test_any_other_failure_keeps_its_message() -> None:
    assert llm.model_error_detail(RuntimeError("boom")) == "Model request failed: boom"


@pytest.mark.parametrize(
    "status, expected",
    [
        (401, False),
        (403, False),
        (400, False),
        (429, True),
        (500, True),
        (503, True),
        (599, True),
        (600, False),
    ],
)
def test_provider_interruption_classifies_only_retryable_statuses(
    status: int, expected: bool
) -> None:
    from pydantic_ai.exceptions import ModelHTTPError

    assert (
        llm.provider_interrupted(ModelHTTPError(status, "synthetic-model")) is expected
    )


def test_provider_interruption_recognizes_sdk_and_transport_errors() -> None:
    import httpx2
    from openai import APIConnectionError

    assert llm.provider_interrupted(
        APIConnectionError(request=httpx2.Request("POST", "https://example.test"))
    )
    assert llm.provider_interrupted(httpx2.ReadTimeout("timeout"))
    assert not llm.provider_interrupted(ValueError("invalid model output"))
