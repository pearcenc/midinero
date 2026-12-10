"""Every model surface follows the selected midinero endpoint (#0359)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest
from openai import APIStatusError
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIResponsesModel

from app import config_diagnostics, llm, model_catalog, model_sources, web_search

ENDPOINT_ID = "a" * 32
FAKE_TOKEN = "synthetic-custom-token"


@pytest.fixture
def active_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MIDINERO_APP_DIR", str(tmp_path))
    endpoint = model_sources.Endpoint(
        id=ENDPOINT_ID,
        name="Example service",
        base_url="https://provider.example.test/v1",
        wire_api="chat",
        models={"chat": "example-chat"},
        efforts={},
    )
    row = SimpleNamespace(
        active_model_source=ENDPOINT_ID,
        custom_model_sources=model_sources.encoded({ENDPOINT_ID: endpoint}),
    )
    model_sources.install(row)
    model_sources.write_token(ENDPOINT_ID, FAKE_TOKEN)
    model_catalog.clear_cache()
    yield endpoint
    model_catalog.clear_cache()
    model_sources.reset()


def test_the_route_and_search_follow_custom_source(active_source) -> None:
    resolution = llm.resolve()
    provider = resolution.provider
    assert provider is not None
    assert provider.provider_id == f"midinero:{ENDPOINT_ID}"
    assert provider.credential == FAKE_TOKEN
    assert llm.route_for("chat", provider).model == "example-chat"
    assert web_search.unavailable_reason(provider) == (
        "custom model endpoints have no verified hosted web search"
    )
    reports = {item.name: item for item in config_diagnostics._provider_reports()}
    assert reports["codex_provider"].value == "Custom endpoint (chat)"
    assert reports["codex_model"].value == "example-chat"
    assert "unavailable" in (reports["web_search"].value or "").lower()
    assert FAKE_TOKEN not in repr(reports)
    assert isinstance(llm.build_model(role="chat"), OpenAIChatModel)


def test_responses_endpoint_keeps_search_unavailable(active_source) -> None:
    responses = replace(active_source, wire_api="responses")
    model_sources.install(
        SimpleNamespace(
            active_model_source=ENDPOINT_ID,
            custom_model_sources=model_sources.encoded({ENDPOINT_ID: responses}),
        )
    )
    assert isinstance(llm.build_model(role="chat"), OpenAIResponsesModel)
    assert "no verified hosted web search" in (web_search.unavailable_reason() or "")


async def test_catalog_and_chat_request_use_only_selected_token(
    active_source, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_ORG_ID", "synthetic-codex-org")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "synthetic-codex-project")
    seen: list[httpx2.Request] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.path.endswith("/models"):
            return httpx2.Response(200, json={"data": [{"id": "example-chat"}]})
        return httpx2.Response(
            200,
            json={
                "id": "synthetic",
                "object": "chat.completion",
                "created": 1,
                "model": "example-chat",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "ok"},
                    }
                ],
            },
        )

    transport = httpx2.MockTransport(respond)
    catalog = await model_catalog.catalog(transport=transport)
    assert [item.id for item in catalog.models] == ["example-chat"]
    assert catalog.source == "Custom endpoint /models"
    provider = llm.resolve().provider
    assert provider is not None
    client = llm._client(provider, max_retries=0, transport=transport)
    await client.chat.completions.create(
        model="example-chat", messages=[{"role": "user", "content": "synthetic ping"}]
    )
    assert [request.url.path for request in seen] == [
        "/v1/models",
        "/v1/chat/completions",
    ]
    assert all(
        request.headers["authorization"] == f"Bearer {FAKE_TOKEN}" for request in seen
    )
    assert "synthetic-codex-org" not in str(seen[1].headers)
    assert "synthetic-codex-project" not in str(seen[1].headers)
    assert json.loads(seen[1].content)["model"] == "example-chat"


async def test_custom_endpoint_redirects_are_not_followed(active_source) -> None:
    seen: list[str] = []

    def redirect(request: httpx2.Request) -> httpx2.Response:
        seen.append(str(request.url))
        return httpx2.Response(
            302, headers={"location": "https://different.example.test/steal"}
        )

    transport = httpx2.MockTransport(redirect)
    catalog = await model_catalog.catalog(transport=transport)
    assert not catalog.available
    provider = llm.resolve().provider
    assert provider is not None
    client = llm._client(provider, max_retries=0, transport=transport)
    with pytest.raises(APIStatusError):
        await client.chat.completions.create(
            model="example-chat", messages=[{"role": "user", "content": "synthetic"}]
        )
    assert len(seen) == 2
    assert all("different.example.test" not in url for url in seen)


def test_missing_token_never_falls_back_to_codex(active_source) -> None:
    model_sources.delete_token(ENDPOINT_ID)
    resolution = llm.resolve()
    assert resolution.provider is None
    assert "needs a token" in (resolution.problem or "")
    assert llm.build_model() is None


def test_switch_to_codex_keeps_custom_token_inactive(
    active_source, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    external = tmp_path / "external"
    external.mkdir()
    (external / "auth.json").write_text(
        json.dumps({"OPENAI_API_KEY": "synthetic-codex-key"})
    )
    monkeypatch.setenv("CODEX_HOME", str(external))
    model_sources.install(
        SimpleNamespace(
            active_model_source="codex",
            custom_model_sources=model_sources.encoded({ENDPOINT_ID: active_source}),
        )
    )
    provider = llm.resolve().provider
    assert provider is not None
    assert provider.credential == "synthetic-codex-key"
    assert provider.credential != FAKE_TOKEN
