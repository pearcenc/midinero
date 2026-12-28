"""Reviewed Playwright download handoff on the initiating MCP session (#0482)."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING
from uuid import uuid4

import httpx
from mcp import ClientSession
from mcp.types import BlobResourceContents, JSONRPCMessage
from pydantic import AnyUrl

from app import chat_policies, sandbox
from app import repositories as repo
from app.chat_attachment_store import captured_attachment, store_attachment
from app.chat_grant import (
    ApprovalDecision,
    ApprovalProposal,
    ChatTurnAborted,
    McpApprovalScope,
)
from app.chat_uploads import clean_upload_name, format_size
from app.tool_runtime import ChatDataRuntime

if TYPE_CHECKING:
    from app.chat_mcp import Service

CAPTURE_TOOL = "browser_capture_downloads"
FILE_LIMIT = 2 * 1024 * 1024
WIRE_LIMIT = 4 * 1024 * 1024
CAPTURE_SECONDS = 300
_URI = re.compile(r"playwright-download://[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_REF = re.compile(
    r"^\s*-?\s*(button|link|combobox|textbox|option|tab)\b(.*?)\[ref=(e[0-9]{1,8})\]",
    re.I,
)
_SAFE_LABEL_WORDS = frozenset(
    [
        "account",
        "accounts",
        "activity",
        "all",
        "apply",
        "bank",
        "banking",
        "cancel",
        "card",
        "checking",
        "choose",
        "close",
        "continue",
        "credit",
        "current",
        "custom",
        "date",
        "dates",
        "december",
        "download",
        "end",
        "export",
        "february",
        "file",
        "filter",
        "format",
        "from",
        "history",
        "january",
        "july",
        "june",
        "last",
        "march",
        "may",
        "month",
        "monthly",
        "november",
        "october",
        "ofx",
        "previous",
        "qfx",
        "report",
        "reports",
        "savings",
        "select",
        "september",
        "start",
        "statement",
        "statements",
        "submit",
        "tab",
        "to",
        "transaction",
        "transactions",
        "year",
        "csv",
        "pdf",
        "april",
        "august",
    ]
)
_AUTH = re.compile(
    r"\b(mfa|2fa|multi.factor authentication|verification code|one.time (?:code|password)|"
    r"enter (?:your )?password|sign.in required|login required)\b|\bpassword[^\n]*\[ref=e\d+\]",
    re.I,
)


class _BoundedStream(httpx.AsyncByteStream):
    def __init__(self, stream: httpx.AsyncByteStream) -> None:
        self.stream = stream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        size = 0
        async for chunk in self.stream:
            size += len(chunk)
            if size > WIRE_LIMIT:
                raise httpx.ReadError("MCP response exceeded its byte limit")
            yield chunk

    async def aclose(self) -> None:
        await self.stream.aclose()


class BoundedTransport(httpx.AsyncHTTPTransport):
    """Cap the verified gateway's JSON replies before the SDK parses them."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        request.headers["accept-encoding"] = "identity"
        request_id = (
            json.loads(request.content).get("id") if request.method == "POST" else None
        )
        try:
            response = await super().handle_async_request(request)
        except httpx.TransportError:
            if request_id is None:
                raise
            return self._failed_reply(request_id)
        if request_id is None:
            if isinstance(response.stream, httpx.AsyncByteStream):
                response.stream = _BoundedStream(response.stream)
            return response

        try:
            content = await self._read_reply(response)
        except Exception:  # noqa: BLE001 - discard the body and preserve the SDK session
            return self._failed_reply(request_id)
        finally:
            await response.aclose()
        return httpx.Response(
            response.status_code, headers=response.headers, content=content
        )

    @staticmethod
    def _failed_reply(request_id: str | int) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {
                    "code": -32002,
                    "message": "The gateway did not return a valid bounded reply",
                },
            },
        )

    @staticmethod
    async def _read_reply(response: httpx.Response) -> bytes:
        length = response.headers.get("content-length", "")
        if (
            response.status_code != 200
            or response.headers.get("content-encoding", "identity").lower()
            != "identity"
            or not response.headers.get("content-type", "")
            .lower()
            .startswith("application/json")
            or (length.isdigit() and (len(length) > 8 or int(length) > WIRE_LIMIT))
        ):
            raise httpx.ReadError("Unexpected gateway response")
        content = bytearray()
        async for chunk in response.aiter_raw():
            if len(content) + len(chunk) > WIRE_LIMIT:
                raise httpx.ReadError("Gateway response exceeded its byte limit")
            content.extend(chunk)
        raw = bytes(content)
        JSONRPCMessage.model_validate_json(raw)
        return raw


def browser_observation(payload: str) -> str:
    """Project affordances without relaying page text, values, URLs or filenames."""
    if _AUTH.search(payload):
        raise ChatTurnAborted(
            "browser_sign_in_required",
            "The browser needs sign-in or verification. Complete it in the dedicated browser, then start a new turn.",
        )
    controls = []
    tabs = []
    for line in payload.splitlines()[:400]:
        if match := _REF.match(line):
            role, label, ref = match.groups()
            tokens = re.findall(r"[a-z]+", label.lower())
            safe = " ".join(word for word in tokens if word in _SAFE_LABEL_WORDS)[:100]
            controls.append(f"{role} {safe} [ref={ref}]")
        if match := re.match(r"^\s*-\s*(\d{1,4}):\s*(\(current\))?", line):
            tabs.append(f"Tab {match[1]}" + (" (current)" if match[2] else ""))
    return (
        "\n".join([*tabs[:24], *controls[:80]])
        or "No supported browser controls were found. Check the browser before continuing."
    )


@dataclass(frozen=True)
class Candidate:
    token: str
    uri: str
    name: str
    size: int | None
    digest: str | None


@dataclass
class DownloadCapture:
    """Own only the resources published for this successful capture operation."""

    expires_at: float
    scope: McpApprovalScope
    turn_id: int
    tab_index: int
    seen: set[str]

    async def candidates(self, session: ClientSession) -> list[Candidate]:
        loop = asyncio.get_running_loop()
        deadline = min(self.expires_at, loop.time() + 2)
        try:
            async with asyncio.timeout_at(deadline):
                while True:
                    page = await session.list_resources()
                    if page.nextCursor or len(page.resources) > 3:
                        return []
                    candidates = []
                    for resource in page.resources:
                        uri = str(resource.uri)
                        if not _URI.fullmatch(uri) or uri in self.seen:
                            continue
                        size = getattr(resource, "size", None)
                        if size is not None and not 0 < size <= FILE_LIMIT:
                            continue
                        digest = getattr(resource, "sha256", None)
                        if digest is not None and (
                            not isinstance(digest, str)
                            or not re.fullmatch(r"[a-fA-F0-9]{64}", digest)
                        ):
                            continue
                        if len(resource.name) > 160:
                            continue
                        candidates.append(
                            Candidate(
                                uuid4().hex,
                                uri,
                                clean_upload_name(resource.name),
                                size,
                                digest,
                            )
                        )
                    if candidates:
                        return candidates
                    await asyncio.sleep(0.15)
        except Exception:  # noqa: BLE001 - a failed resource list offers no authority
            return []

    async def eligible(self, runtime: ChatDataRuntime) -> bool:
        from app.chat_mcp import current

        if not runtime.chat_admin or runtime.turn_id != self.turn_id:
            return False
        async with runtime.session_factory() as db:
            await runtime.check_playbook(db)
            active = await chat_policies.active(db, self.scope.session_id, self.turn_id)
        service = current(self.scope)
        return (
            active
            and service is not None
            and service.capture_downloads
            and asyncio.get_running_loop().time() < self.expires_at
        )

    async def offer(
        self,
        runtime: ChatDataRuntime,
        service: Service,
        session: ClientSession,
    ) -> str | None:
        if not await self.eligible(runtime):
            return None
        candidates = await self.candidates(session)
        if not candidates or not await self.eligible(runtime):
            return None
        self.seen.update(candidate.uri for candidate in candidates)
        grant = runtime.approvals.new_grant_id()
        tool = "attach_mcp_resource"
        options = frozenset(candidate.token for candidate in candidates)
        changes = {
            "columns": ["Source", "File", "Size", "Destination"],
            "rows": [
                [
                    service.name,
                    candidate.name,
                    format_size(candidate.size)
                    if candidate.size is not None
                    else "Unknown",
                    f"Chat {self.scope.session_id}",
                ]
                for candidate in candidates
            ],
            "selectionIds": [candidate.token for candidate in candidates],
        }
        description = "Attach a captured file"
        runtime.approvals.register(
            grant,
            ApprovalProposal(
                grant_id=grant,
                tool=tool,
                description=description,
                kind="attachment",
                turn_id=self.turn_id,
                changes=changes,
                selection_ids=options,
                mcp_scope=self.scope,
            ),
        )
        call_id = await runtime.audit.record_start(
            tool_name=tool,
            args={},
            kind="write",
            safety_verdict="allow",
        )
        error: str | None = None
        outcome = "denied"
        try:
            async with asyncio.timeout_at(self.expires_at):
                await runtime.emit(
                    {"type": "tool", "tool": tool, "kind": "write", "status": "start"}
                )
                await runtime.emit(
                    {
                        "type": "approval_request",
                        "grantId": grant,
                        "tool": tool,
                        "description": description,
                        "changes": changes,
                        "safety_verdict": "allow",
                        "approval_kind": "attachment",
                        "mcp_session_id": self.scope.session_id,
                        "turn_id": self.turn_id,
                    }
                )
                decision = await runtime.approvals.await_decision(grant)
                if (
                    not isinstance(decision, ApprovalDecision)
                    or decision.decision != "approved"
                ):
                    error = "The file was not attached."
                elif not await self.eligible(runtime):
                    outcome = "blocked"
                    error = "The capture or chat access changed. Start a fresh capture."
                else:
                    outcome = "approved"
                    selected = next(
                        option
                        for option in candidates
                        if option.token == (decision.selection_ids or (None,))[0]
                    )
                    upload_id, name, importable = await self.transfer(
                        runtime, session, selected, grant
                    )
                    if importable:
                        await runtime.emit(
                            {
                                "type": "open_import",
                                "session_id": self.scope.session_id,
                                "upload_id": upload_id,
                                "name": name,
                            }
                        )
        except TimeoutError:
            outcome = "timeout"
            error = "The capture expired. Start a fresh capture to attach a file."
        except ValueError, OSError, RuntimeError:
            outcome = "failed"
            error = "The captured file could not be validated or transferred. Start a fresh capture."
        finally:
            runtime.approvals.discard(grant)

        await runtime.audit.record_decision(
            call_id,
            human_decision=outcome,
            executed=error is None,
            approval_selection={
                "mcp_registration": self.scope.registration_reference()
            },
            terminal_status="succeeded"
            if error is None
            else "failed"
            if outcome in {"approved", "failed"}
            else outcome,
        )
        await runtime.emit(
            {
                "type": "tool_result",
                "tool": tool,
                "kind": "write",
                "grantId": grant,
                "ok": error is None,
                "approved": outcome == "approved",
                "error": error,
            }
        )
        return (
            error
            or "The user approved a captured file and it was attached. Any statement import requires its own review."
        )

    async def transfer(
        self,
        runtime: ChatDataRuntime,
        session: ClientSession,
        candidate: Candidate,
        grant_id: str,
    ) -> tuple[int, str, str | None]:
        try:
            response = await session.read_resource(AnyUrl(candidate.uri))
        except Exception as exc:  # noqa: BLE001 - do not leak MCP errors or identifiers
            raise ValueError("Unreadable capture") from exc
        limit = min(FILE_LIMIT, runtime.settings.chat_upload_max_bytes)
        if len(response.contents) != 1:
            raise ValueError("Expected one captured file")
        payload = response.contents[0]
        if (
            not isinstance(payload, BlobResourceContents)
            or str(payload.uri) != candidate.uri
            or len(payload.blob) > 4 * ((limit + 2) // 3)
        ):
            raise ValueError("Invalid captured file")
        try:
            data = base64.b64decode(payload.blob, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError("Invalid captured file encoding") from exc
        if (
            not 0 < len(data) <= limit
            or (candidate.size is not None and len(data) != candidate.size)
            or (
                candidate.digest is not None
                and sha256(data).hexdigest() != candidate.digest.lower()
            )
        ):
            raise ValueError("Captured file metadata mismatch")
        receipt = f"{grant_id}.{candidate.token}"
        async with runtime.session_factory() as db:
            await (await db.connection()).exec_driver_sql("BEGIN IMMEDIATE")
            upload = await captured_attachment(
                db, receipt, session_id=self.scope.session_id
            )
            if upload is None:
                chat = await repo.get_chat_session(db, self.scope.session_id)
                if chat is None or not await self.eligible(runtime):
                    raise ValueError("Capture access changed")
                host = sandbox.local_sandbox(runtime.settings, chat.uid)
                if host is None:
                    raise ValueError("Uploads need a local workspace")
                taken = {row.name for row in await repo.list_chat_uploads(db, chat.id)}
                upload = await store_attachment(
                    db,
                    host,
                    session_id=chat.id,
                    original_name=candidate.name,
                    data=data,
                    max_file_bytes=limit,
                    taken=taken,
                    receipt=receipt,
                    turn_id=self.turn_id,
                )
                try:
                    await db.commit()
                except BaseException:
                    await host.remove_upload(upload.name)
                    raise
            return upload.id, upload.name, upload.importable
