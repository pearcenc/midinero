"""The one seam every model call is built through (#0326).

The chat agent and the safety judge take their model from :func:`build_model`, which resolves the active source through
:mod:`app.model_sources` on every call. Codex remains the default; midinero-managed
endpoints use separate metadata and token files (#0359).
Nothing else in the app constructs a model client.

The supported auth modes and wire shapes:

* **API key** — the profile's provider, through the OpenAI SDK, over the wire
  API the profile names (Responses for the built-in ``openai`` provider).
* **ChatGPT sign-in** — the endpoint Codex uses for that mode,
  ``<chatgpt_base_url>/codex/responses``, with the access token as the bearer
  and the ``chatgpt-account-id`` header. That backend is not a published
  contract; what it requires is adapted in one place, :class:`ChatGPTTransport`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Final, Literal

import httpx2
from openai import APIConnectionError, AsyncOpenAI, DefaultAsyncHttpxClient
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.openai import (
    OpenAIChatModel,
    OpenAIChatModelSettings,
    OpenAIResponsesModel,
    OpenAIResponsesModelSettings,
)
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings

from app import codex_profile, model_sources, runtime_settings
from app.codex_profile import LOGIN_HINT, ResolvedProvider

#: Request parameters the ChatGPT backend rejects; Codex never sends them.
_CHATGPT_UNSUPPORTED: Final = ("temperature", "top_p", "max_output_tokens")
_INSTRUCTION_ROLES: Final = frozenset({"system", "developer"})
NO_MODEL: Final = (
    "the Codex profile names no model; set `model` in config.toml or a chat "
    "model on Settings > AI Models and API"
)


def resolve() -> codex_profile.Resolution:
    """The active source, read at the point of use."""
    return model_sources.resolve()


def unavailable_reason() -> str | None:
    """Why no model can be built right now, or ``None`` when one can."""
    resolution = resolve()
    if resolution.provider is None:
        return resolution.problem
    if not route_for("chat", resolution.provider).model:
        return NO_MODEL
    return None


def not_configured_detail() -> str:
    """The chat-facing message for a model that cannot be built."""
    return f"AI chat is not configured: {unavailable_reason() or NO_MODEL}."


#: The model route, with its stored model and effort (#0330).
Role = Literal["chat"]


@dataclass(frozen=True, slots=True)
class Route:
    """The model and reasoning effort one route sends."""

    model: str
    reasoning_effort: str | None


#: What an empty route sends on the built-in ``openai`` provider: modest models
#: and efforts, so a fresh install does not run everything on the profile's.
BUILT_IN_ROUTES: Final[dict[Role, Route]] = {
    "chat": Route(model="gpt-6.1-sol", reasoning_effort="low"),
}


def default_route(role: Role, provider: ResolvedProvider | None) -> Route:
    """What an empty route sends: the built-in default on ``openai``, else the
    Codex profile's model and effort (another provider serves other names)."""
    if provider is None:
        return Route(model="", reasoning_effort=None)
    if provider.provider_id.startswith("midinero:"):
        endpoint = model_sources.current().endpoints.get(
            provider.provider_id.removeprefix("midinero:")
        )
        if endpoint is None:
            return Route(model="", reasoning_effort=None)
        return Route(
            model=endpoint.models.get(role, ""),
            reasoning_effort=endpoint.efforts.get(role) or None,
        )
    if provider.provider_id == "openai":
        return BUILT_IN_ROUTES[role]
    return Route(model=provider.model or "", reasoning_effort=provider.reasoning_effort)


def route_for(role: Role, provider: ResolvedProvider | None = None) -> Route:
    """The effective model and effort for ``role``: each stored value, else the
    route's default (:func:`default_route`)."""
    stored = runtime_settings.current()
    if provider is None:
        provider = resolve().provider
    default = default_route(role, provider)
    if provider is not None and provider.provider_id.startswith("midinero:"):
        return default
    model, effort = {
        "chat": (stored.chat_model, stored.chat_reasoning_effort),
    }[role]
    return Route(
        model=model or default.model,
        reasoning_effort=effort or default.reasoning_effort,
    )


def chat_model_name(provider: ResolvedProvider | None = None) -> str:
    """The effective chat model."""
    return route_for("chat", provider).model


def _hoist_instructions(body: dict[str, Any]) -> None:
    """Move leading system/developer input items into ``instructions``."""
    items = body.get("input")
    if not isinstance(items, list):
        return
    hoisted: list[str] = []
    while (
        items
        and isinstance(items[0], dict)
        and items[0].get("role") in _INSTRUCTION_ROLES
    ):
        content = items.pop(0).get("content")
        if isinstance(content, str):
            hoisted.append(content)
        elif isinstance(content, list):
            hoisted.extend(
                str(part.get("text", "")) for part in content if isinstance(part, dict)
            )
    existing = body.get("instructions")
    if isinstance(existing, str) and existing:
        hoisted.append(existing)
    if hoisted:
        body["instructions"] = "\n\n".join(hoisted)


def adapt_chatgpt_body(body: dict[str, Any]) -> dict[str, Any]:
    """Shape a Responses request the way the ChatGPT backend accepts it.

    It requires ``instructions`` and ``store: false``, streams only, and rejects
    the sampling and length parameters (#0326 Outcome).
    """
    adapted = dict(body)
    _hoist_instructions(adapted)
    adapted.setdefault("instructions", "")
    adapted["store"] = False
    adapted["stream"] = True
    for name in _CHATGPT_UNSUPPORTED:
        adapted.pop(name, None)
    return adapted


class ChatGPTTransport(httpx2.AsyncBaseTransport):
    """Adapts each ``/responses`` request body for the ChatGPT backend."""

    def __init__(self, inner: httpx2.AsyncBaseTransport | None = None) -> None:
        self._inner = inner or httpx2.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST" and request.url.path.endswith("/responses"):
            body = json.loads(await request.aread() or b"{}")
            content = json.dumps(adapt_chatgpt_body(body)).encode("utf-8")
            headers = [
                (k, v) for k, v in request.headers.raw if k.lower() != b"content-length"
            ]
            request = httpx2.Request(
                request.method,
                request.url,
                headers=headers,
                content=content,
                extensions=request.extensions,
            )
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


class StreamOnlyResponsesModel(OpenAIResponsesModel):
    """A Responses model whose non-streamed request is assembled from a stream.

    The ChatGPT backend answers only ``stream: true``, and ``Agent.run`` asks for a whole response.
    """

    async def request(
        self,
        messages: list[Any],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> Any:
        async with self.request_stream(
            messages, model_settings, model_request_parameters
        ) as streamed:
            async for _ in streamed:
                pass
        return streamed.get()


def _client(
    provider: ResolvedProvider,
    *,
    max_retries: int,
    transport: httpx2.AsyncBaseTransport | None,
) -> AsyncOpenAI:
    headers = dict(provider.http_headers)
    if provider.auth_mode == "chatgpt":
        headers["chatgpt-account-id"] = provider.account_id or ""
        headers["OpenAI-Beta"] = "responses=experimental"
        transport = ChatGPTTransport(transport)
    custom = provider.provider_id.startswith("midinero:")
    return AsyncOpenAI(
        base_url=provider.base_url,
        # A keyless local provider still needs a value for the SDK to send.
        api_key=provider.credential or "unused",
        organization="" if custom else None,
        project="" if custom else None,
        max_retries=max_retries,
        default_headers=headers,
        # The SDK's own client class, so its timeout and limits are kept.
        http_client=(
            DefaultAsyncHttpxClient(transport=transport, follow_redirects=False)
            if transport or custom
            else None
        ),
    )


def model_for(
    provider: ResolvedProvider,
    model_name: str,
    *,
    reasoning_effort: str | None = None,
    max_retries: int = 0,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> Model:
    """The pydantic-ai model for a resolved provider (pure but for the client).

    ``reasoning_effort`` overrides the profile's; ``None`` keeps it.
    """
    effort = reasoning_effort or provider.reasoning_effort
    openai_provider = OpenAIProvider(
        openai_client=_client(provider, max_retries=max_retries, transport=transport)
    )
    if provider.wire_api == "chat":
        chat_settings = OpenAIChatModelSettings()
        if effort:
            chat_settings["openai_reasoning_effort"] = effort  # type: ignore[typeddict-item]
        return OpenAIChatModel(
            model_name, provider=openai_provider, settings=chat_settings
        )
    # The SDK constructs streamed citations without validating their lazy schema (#0335).
    from openai.types.responses.response_output_text_annotation_added_event import (
        AnnotationURLCitation,
    )

    AnnotationURLCitation.model_rebuild()
    settings = OpenAIResponsesModelSettings(
        openai_include_web_search_sources=True, openai_include_raw_annotations=True
    )
    if effort:
        settings["openai_reasoning_effort"] = effort  # type: ignore[typeddict-item]
    if provider.auth_mode == "chatgpt":
        # Nothing is stored server-side, so no item may be referenced by id.
        settings["openai_store"] = False
        settings["openai_send_reasoning_ids"] = False
        return StreamOnlyResponsesModel(
            model_name, provider=openai_provider, settings=settings
        )
    return OpenAIResponsesModel(model_name, provider=openai_provider, settings=settings)


def build_model(
    model_name: str | None = None, *, role: Role = "chat", max_retries: int = 0
) -> Model | None:
    """The configured model, or ``None`` when the Codex profile cannot supply one.

    ``role`` picks the stored route (model and effort); ``model_name`` replaces
    only its model, for an eval that names one.
    """
    provider = resolve().provider
    if provider is None:
        return None
    route = route_for(role, provider)
    name = model_name or route.model
    if not name:
        return None
    return model_for(
        provider,
        name,
        reasoning_effort=route.reasoning_effort,
        max_retries=max_retries,
    )


def provider_interrupted(exc: BaseException) -> bool:
    """Recognize transport failures and retryable provider responses (#0341)."""
    status = getattr(exc, "status_code", None)
    return (
        isinstance(exc, (APIConnectionError, httpx2.TransportError))
        or isinstance(status, int)
        and (status == 429 or 500 <= status < 600)
    )


def model_error_detail(exc: BaseException) -> str:
    """The chat-facing text for a failed model call.

    A rejected ChatGPT sign-in says what to do about it rather than echoing the
    provider's body; anything else keeps the exception's own message.
    """
    status = getattr(exc, "status_code", None)
    if status in {401, 403}:
        provider = resolve().provider
        if provider is not None and provider.auth_mode == "chatgpt":
            return f"The ChatGPT sign-in Codex uses was rejected (HTTP {status}); {LOGIN_HINT}."
        if provider is not None and provider.provider_id.startswith("midinero:"):
            return f"The selected model endpoint rejected its token (HTTP {status})."
        return f"The model provider rejected the Codex credential (HTTP {status})."
    if model_sources.current().active != "codex":
        return "The selected model endpoint could not complete the request."
    return f"Model request failed: {exc}"
