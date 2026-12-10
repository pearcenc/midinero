"""A fake Responses API stream for tests that drive a real OpenAI model class.

The model talks to an ``httpx2.MockTransport`` that answers with these server-sent
events, so a test exercises pydantic-ai's own parsing — hosted ``web_search_call``
items included (#0329) — without reaching the network.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

import httpx2

RESPONSE: dict[str, Any] = {
    "id": "resp_1",
    "object": "response",
    "created_at": 0,
    "model": "gpt-test-model",
    "parallel_tool_calls": True,
    "tool_choice": "auto",
    "tools": [],
}
USAGE: dict[str, Any] = {
    "input_tokens": 10,
    "input_tokens_details": {"cached_tokens": 0},
    "output_tokens": 1,
    "output_tokens_details": {"reasoning_tokens": 0},
    "total_tokens": 11,
}


def message(text: str, item_id: str = "msg_1") -> dict[str, Any]:
    return {
        "id": item_id,
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }


def search_call(
    query: str, item_id: str = "ws_1", status: str = "completed"
) -> dict[str, Any]:
    """A hosted ``web_search_call`` item, as the provider streams it."""
    return {
        "id": item_id,
        "type": "web_search_call",
        "status": status,
        "action": {"type": "search", "query": query},
    }


def function_call(
    name: str, arguments: dict[str, Any], call_id: str = "call_1"
) -> dict[str, Any]:
    return {
        "id": f"fc_{call_id}",
        "type": "function_call",
        "status": "completed",
        "call_id": call_id,
        "name": name,
        "arguments": json.dumps(arguments),
    }


def stream(items: Sequence[dict[str, Any]]) -> bytes:
    """The SSE body of one streamed response carrying ``items`` in order."""
    events: list[dict[str, Any]] = [
        {
            "type": "response.created",
            "response": {**RESPONSE, "status": "in_progress", "output": []},
        }
    ]
    for index, item in enumerate(items):
        events.append(
            {
                "type": "response.output_item.added",
                "output_index": index,
                "item": {**item, "status": "in_progress"}
                | ({"content": []} if item["type"] == "message" else {}),
            }
        )
        if item["type"] == "message":
            events.append(
                {
                    "type": "response.output_text.delta",
                    "item_id": item["id"],
                    "output_index": index,
                    "content_index": 0,
                    "delta": item["content"][0]["text"],
                    "logprobs": [],
                }
            )
        if item["type"] == "message":
            for annotation_index, annotation in enumerate(
                item["content"][0].get("annotations", [])
            ):
                events.append(
                    {
                        "type": "response.output_text.annotation.added",
                        "item_id": item["id"],
                        "output_index": index,
                        "content_index": 0,
                        "annotation_index": annotation_index,
                        "annotation": annotation,
                    }
                )
            events.append(
                {
                    "type": "response.output_text.done",
                    "item_id": item["id"],
                    "output_index": index,
                    "content_index": 0,
                    "text": item["content"][0]["text"],
                    "logprobs": [],
                }
            )
        events.append(
            {"type": "response.output_item.done", "output_index": index, "item": item}
        )
    events.append(
        {
            "type": "response.completed",
            "response": {
                **RESPONSE,
                "status": "completed",
                "output": list(items),
                "usage": USAGE,
            },
        }
    )
    return b"".join(
        f"event: {e['type']}\ndata: {json.dumps({**e, 'sequence_number': n})}\n\n".encode()
        for n, e in enumerate(events)
    )


def transport(
    *responses: Sequence[dict[str, Any]], seen: list[httpx2.Request] | None = None
) -> httpx2.MockTransport:
    """Answer each ``/responses`` request with the next response's items."""
    queue = list(responses)

    def handler(request: httpx2.Request) -> httpx2.Response:
        if seen is not None:
            seen.append(request)
        items = queue.pop(0) if queue else [message("done")]
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=stream(items)
        )

    handler_: Callable[[httpx2.Request], httpx2.Response] = handler
    return httpx2.MockTransport(handler_)
