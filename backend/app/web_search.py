"""Web search through the Codex provider's hosted tool (#0329).

The Responses API — the ChatGPT backend Codex signs in to and the built-in
``openai`` provider alike — runs a hosted ``web_search`` tool itself and returns
its results inside the model's own response. When a session turns search on,
:class:`HostedWebSearch` attaches that tool (``{"type": "web_search",
"external_web_access": <live>}``, the shape Codex sends) to each model request
of the turn; there is no search client, key or result framing in the app.

The provider issues the query, so the app no longer sees it before it leaves.
What still holds: the model only receives what the app sends it, the persona
forbids PII in a query, and every search the provider made is read back from
the response's ``web_search_call`` items into the tool audit and the SSE frames
(:func:`call_record`). The per-turn bound is the app's: once a turn has made
``web_search_max_uses`` searches, later requests carry no search tool. Within one
response the provider decides; the ChatGPT backend rejects ``max_tool_calls``
and pydantic-ai sends no ``max_uses`` to OpenAI (#0329 Outcome).

A Chat Completions provider has no hosted search; neither does a midinero-managed
endpoint, even when it uses Responses, until that capability is verified.
:func:`unavailable_reason` says so, and a session's search toggle is then
inert rather than a failure.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import urlsplit

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import (
    ModelResponse,
    NativeToolCallPart,
    NativeToolReturnPart,
    TextPart,
)
from pydantic_ai.native_tools import WebSearchTool

from app import model_sources
from app.codex_profile import ResolvedProvider
from app.tool_runtime import ChatDataRuntime

TOOL_NAME: Final = "web_search"
#: The classification workflow's own budget, on top of the per-turn bound.


def unavailable_reason(provider: ResolvedProvider | None = None) -> str | None:
    """Why the provider cannot search, or ``None`` when it can.

    No profile at all is not a search problem — chat itself is unavailable then,
    and says so — so it reports ``None`` here.
    """
    if provider is None:
        provider = model_sources.resolve().provider
    if model_sources.current().active != "codex" or (
        provider is not None and provider.provider_id.startswith("midinero:")
    ):
        return "custom model endpoints have no verified hosted web search"
    if provider is None or provider.wire_api == "responses":
        return None
    return (
        f"the Codex provider {provider.provider_name!r} uses the Chat Completions "
        "API, which has no hosted web search"
    )


def _domain(url: object) -> str | None:
    if not isinstance(url, str) or not url:
        return None
    return urlsplit(url).hostname or None


def call_record(
    call: NativeToolCallPart, result: NativeToolReturnPart | None
) -> tuple[dict[str, Any], str]:
    """The audit arguments and status for one hosted search call (pure).

    The arguments are the provider's ``action`` — ``search`` with its query (and
    sub-queries), or ``open_page`` / ``find_in_page`` with a URL — plus the
    domains it touched, from that URL or the result's sources.
    """
    raw = call.args if isinstance(call.args, dict) else {}
    args: dict[str, Any] = {
        key: raw[key]
        for key in ("type", "query", "queries", "url", "pattern")
        if key in raw
    }
    content = result.content if result is not None else None
    sources = content.get("sources") if isinstance(content, dict) else None
    urls = [raw.get("url")] + [
        source.get("url")
        for source in (sources if isinstance(sources, list) else [])
        if isinstance(source, dict)
    ]
    domains = sorted({d for url in urls if (d := _domain(url))})
    if domains:
        args["domains"] = domains
    status = content.get("status") if isinstance(content, dict) else None
    return args, str(status or "unknown")


def _search_calls(
    response: ModelResponse,
) -> list[tuple[NativeToolCallPart, NativeToolReturnPart | None]]:
    returns = {
        part.tool_call_id: part
        for part in response.parts
        if isinstance(part, NativeToolReturnPart) and part.tool_name == TOOL_NAME
    }
    return [
        (part, returns.get(part.tool_call_id))
        for part in response.parts
        if isinstance(part, NativeToolCallPart) and part.tool_name == TOOL_NAME
    ]


@dataclass
class HostedWebSearch(AbstractCapability[ChatDataRuntime]):
    """Attach the provider's search per request, and audit what it searched."""

    max_uses: int
    live: bool
    #: An extra per-request condition (the classification workflow's phase).
    gate: Callable[[ChatDataRuntime], bool] | None = None

    def _tool(self, ctx: RunContext[ChatDataRuntime]) -> WebSearchTool | None:
        runtime = ctx.deps
        if runtime.web_search_calls >= self.max_uses:
            return None
        if self.gate is not None and not self.gate(runtime):
            return None
        return WebSearchTool(external_web_access=self.live)

    def get_native_tools(self) -> list[Any]:
        return [self._tool]

    async def after_model_request(
        self,
        ctx: RunContext[ChatDataRuntime],
        *,
        request_context: Any,
        response: ModelResponse,
    ) -> ModelResponse:
        del request_context
        for call, result in _search_calls(response):
            await _record(ctx.deps, call, result)
        return response


async def _record(
    runtime: ChatDataRuntime,
    call: NativeToolCallPart,
    result: NativeToolReturnPart | None,
) -> None:
    """One provider search, into the audit, the counters and the stream."""
    args, status = call_record(call, result)
    kind = "search" if args.get("type") == "search" else "page_read"
    if kind == "search":
        runtime.web_search_calls += 1
    else:
        runtime.web_page_reads += 1
    call_id = await runtime.audit.record_start(
        tool_name=TOOL_NAME, args=args, kind=kind, safety_verdict="allow"
    )
    ok = status == "completed"
    await runtime.audit.record_outcome(
        call_id,
        terminal_status="succeeded" if ok else "failed",
        error_code=None if ok else status,
    )
    frame = {"tool": TOOL_NAME, "kind": kind, "args": args}
    await runtime.emit({"type": "tool", "status": "start", **frame})
    await runtime.emit(
        {"type": "tool_result", "ok": ok, **frame}
        | ({} if ok else {"error": f"search {status}"})
    )


def answer_citations(result: Any) -> list[dict[str, Any]]:
    """Keep structured URL citations from the final model answer only."""
    messages: list[Any] = getattr(result, "new_messages", lambda: [])()
    response = next(
        (
            message
            for message in reversed(messages)
            if isinstance(message, ModelResponse)
        ),
        None,
    )
    if response is None:
        return []
    citations: list[dict[str, Any]] = []
    for part in response.parts:
        if not isinstance(part, TextPart):
            continue
        for raw in (part.provider_details or {}).get("annotations", []):
            if not isinstance(raw, dict) or raw.get("type") != "url_citation":
                continue
            url, title = raw.get("url"), raw.get("title")
            start, end = raw.get("start_index"), raw.get("end_index")
            try:
                parsed = urlsplit(url) if isinstance(url, str) else None
            except ValueError:
                continue
            if (
                parsed is None
                or not isinstance(title, str)
                or parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or not isinstance(start, int)
                or isinstance(start, bool)
                or not isinstance(end, int)
                or isinstance(end, bool)
                or not 0 <= start <= end
            ):
                continue
            citations.append(
                {"url": url, "title": title, "start_index": start, "end_index": end}
            )
    return citations
