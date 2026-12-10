"""The model list behind the Settings dropdowns (#0330). No test reaches the network."""

from __future__ import annotations

import json
from pathlib import Path

import httpx2
import pytest

from app import model_catalog
from app.codex_profile import ResolvedProvider
from app.model_catalog import ModelCatalog, ModelOption

CHATGPT = ResolvedProvider(
    provider_id="openai",
    provider_name="OpenAI",
    auth_mode="chatgpt",
    base_url="https://chatgpt.example/backend-api/codex",
    wire_api="responses",
    model="gpt-a",
    reasoning_effort="medium",
    credential="access-token-not-real",
    account_id="acct-not-real",
)
API_KEY = ResolvedProvider(
    provider_id="openai",
    provider_name="OpenAI",
    auth_mode="api_key",
    base_url="https://api.example/v1",
    wire_api="responses",
    model="gpt-a",
    reasoning_effort=None,
    credential="sk-not-real",
)

#: The shape of Codex's ``/codex/models`` answer and of ``models_cache.json``.
CODEX_MODELS = {
    "models": [
        {
            "slug": "gpt-b",
            "display_name": "GPT-B",
            "visibility": "list",
            "priority": 2,
            "default_reasoning_level": "medium",
            "supported_reasoning_levels": [
                {"effort": "high"},
                {"effort": "low"},
                {"effort": "medium"},
            ],
        },
        {
            "slug": "gpt-a",
            "display_name": "GPT-A",
            "description": "The workhorse.",
            "visibility": "list",
            "priority": 1,
            "default_reasoning_level": "low",
            "supported_reasoning_levels": [{"effort": "low"}, {"effort": "max"}],
        },
        {"slug": "gpt-hidden", "visibility": "hide", "priority": 0},
        {"display_name": "no slug", "visibility": "list"},
    ]
}


def test_codex_models_keep_listed_ones_in_priority_order() -> None:
    models = model_catalog.parse_codex_models(CODEX_MODELS)
    assert [m.id for m in models] == ["gpt-a", "gpt-b"]
    assert models[0] == ModelOption(
        id="gpt-a",
        display_name="GPT-A",
        description="The workhorse.",
        efforts=("low", "max"),
        default_effort="low",
    )
    # Efforts come back in reasoning order, not the order the list gave.
    assert models[1].efforts == ("low", "medium", "high")


@pytest.mark.parametrize("payload", [None, [], {"models": "x"}, {"data": []}])
def test_a_codex_list_of_the_wrong_shape_is_refused(payload: object) -> None:
    with pytest.raises(ValueError):
        model_catalog.parse_codex_models(payload)


def test_openai_models_drop_what_cannot_chat() -> None:
    payload = {
        "data": [
            {"id": "gpt-b"},
            {"id": "text-embedding-3-small"},
            {"id": "gpt-a"},
            {"id": "whisper-1"},
            {"id": "gpt-image-1"},
            {"object": "model"},
        ]
    }
    ids = [
        m.id for m in model_catalog.parse_openai_models(payload, provider_id="openai")
    ]
    assert ids == ["gpt-a", "gpt-b"]
    # Another provider's names are its own business: nothing is filtered.
    other = model_catalog.parse_openai_models(payload, provider_id="oss")
    assert "text-embedding-3-small" in [m.id for m in other]


async def test_chatgpt_mode_asks_the_codex_endpoint(tmp_path: Path) -> None:
    (tmp_path / "models_cache.json").write_text(
        json.dumps({"client_version": "9.9.9", "models": []}), encoding="utf-8"
    )
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=CODEX_MODELS)

    result = await model_catalog.fetch(
        CHATGPT, home=tmp_path, transport=httpx2.MockTransport(handler)
    )
    assert result.available
    assert [m.id for m in result.models] == ["gpt-a", "gpt-b"]
    assert result.source == "ChatGPT model list"
    (request,) = seen
    assert request.url.path == "/backend-api/codex/models"
    # The client version Codex last used, so the list matches what it shows.
    assert request.url.params["client_version"] == "9.9.9"
    assert request.headers["authorization"] == "Bearer access-token-not-real"
    assert request.headers["chatgpt-account-id"] == "acct-not-real"


async def test_chatgpt_mode_falls_back_to_the_codex_cache(tmp_path: Path) -> None:
    (tmp_path / "models_cache.json").write_text(
        json.dumps({"fetched_at": "2026-10-06T12:00:00Z", **CODEX_MODELS}),
        encoding="utf-8",
    )
    result = await model_catalog.fetch(
        CHATGPT,
        home=tmp_path,
        transport=httpx2.MockTransport(lambda request: httpx2.Response(401)),
    )
    assert result.available
    assert [m.id for m in result.models] == ["gpt-a", "gpt-b"]
    assert result.source is not None
    assert "Codex's model cache (2026-10-06T12:00:00Z" in result.source
    assert "HTTP 401" in result.source


async def test_chatgpt_mode_with_no_cache_is_unavailable(tmp_path: Path) -> None:
    result = await model_catalog.fetch(
        CHATGPT,
        home=tmp_path,
        transport=httpx2.MockTransport(lambda request: httpx2.Response(503)),
    )
    assert not result.available
    assert result.problem is not None
    assert "HTTP 503" in result.problem
    assert result.models == ()


async def test_api_key_mode_asks_the_provider(tmp_path: Path) -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"data": [{"id": "gpt-a"}]})

    result = await model_catalog.fetch(
        API_KEY, home=tmp_path, transport=httpx2.MockTransport(handler)
    )
    assert [m.id for m in result.models] == ["gpt-a"]
    assert seen[0].url == "https://api.example/v1/models"
    assert seen[0].headers["authorization"] == "Bearer sk-not-real"
    assert "chatgpt-account-id" not in seen[0].headers


async def test_a_network_error_is_a_reason_not_a_crash(tmp_path: Path) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    result = await model_catalog.fetch(
        API_KEY, home=tmp_path, transport=httpx2.MockTransport(handler)
    )
    assert not result.available
    assert result.problem == "the model list could not be fetched (ConnectError)"


async def test_a_non_json_answer_is_a_reason(tmp_path: Path) -> None:
    result = await model_catalog.fetch(
        API_KEY,
        home=tmp_path,
        transport=httpx2.MockTransport(lambda r: httpx2.Response(200, text="<html>")),
    )
    assert not result.available


async def test_no_profile_is_unavailable_with_its_reason() -> None:
    result = await model_catalog.catalog()
    assert not result.available
    assert result.problem is not None
    assert "no Codex profile" in result.problem


async def test_the_list_is_cached_per_provider(
    codex_configured: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def fake_fetch(provider, *, home, transport=None):
        calls.append(provider.auth_mode)
        return ModelCatalog(models=(ModelOption("m", "m"),), source="fake")

    monkeypatch.setattr(model_catalog, "fetch", fake_fetch)
    first = await model_catalog.catalog()
    second = await model_catalog.catalog()
    assert first is second
    assert calls == ["api_key"]
    model_catalog.clear_cache()
    await model_catalog.catalog()
    assert calls == ["api_key", "api_key"]


LISTED = model_catalog._catalog(model_catalog.parse_codex_models(CODEX_MODELS), "test")
CHAT_ONLY = {"chat_model": "gpt-a"}


def test_a_model_the_list_does_not_offer_is_refused() -> None:
    refused = model_catalog.validate_updates(LISTED, {"chat_model": "gpt-x"}, CHAT_ONLY)
    assert refused == ("chat_model", "'gpt-x' is not offered by this provider")
    assert (
        model_catalog.validate_updates(LISTED, {"chat_model": "gpt-b"}, CHAT_ONLY)
        is None
    )
    # Empty is the fallback, never a model name to check.
    assert model_catalog.validate_updates(LISTED, {"chat_model": ""}, CHAT_ONLY) is None


def test_with_no_list_any_model_is_saved() -> None:
    unavailable = ModelCatalog(problem="offline")
    assert (
        model_catalog.validate_updates(unavailable, {"chat_model": "gpt-x"}, CHAT_ONLY)
        is None
    )


def test_an_effort_is_checked_against_the_model_it_will_be_sent_with() -> None:
    refused = model_catalog.validate_updates(
        LISTED, {"chat_reasoning_effort": "high"}, CHAT_ONLY
    )
    assert refused is not None
    assert refused[0] == "chat_reasoning_effort"
    assert "low, max" in refused[1]
    assert (
        model_catalog.validate_updates(
            LISTED, {"chat_reasoning_effort": "max"}, CHAT_ONLY
        )
        is None
    )


def test_with_no_list_an_effort_must_be_one_codex_accepts() -> None:
    unavailable = ModelCatalog(problem="offline")
    assert (
        model_catalog.validate_updates(
            unavailable, {"chat_reasoning_effort": "high"}, CHAT_ONLY
        )
        is None
    )
    refused = model_catalog.validate_updates(
        unavailable, {"chat_reasoning_effort": "turbo"}, CHAT_ONLY
    )
    assert refused is not None
    assert refused[0] == "chat_reasoning_effort"
