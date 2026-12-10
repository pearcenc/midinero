"""Unit tests for the Pyvisor compute client and its pure bounds.

DB-free and network-free: the :class:`app.pyvisor_client.PyvisorClient` is
exercised against an injected ``httpx.MockTransport``, so no test touches the
real compute service. Covers the pure ``validate_compute`` / ``compute_session_id``
helpers and the client's run+poll+error-mapping behavior.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest

from app import pyvisor_client as pv

# ---- pure bounds (derivation-doctrine style: deterministic, no I/O) ---------


def test_validate_compute_accepts_valid() -> None:
    assert pv.validate_compute("print(1 + 1)", None) is None
    assert pv.validate_compute("print(1 + 1)", 30) is None
    assert pv.validate_compute("print(1 + 1)", 1) is None
    assert pv.validate_compute("print(1 + 1)", pv.MAX_TIMEOUT_SECONDS) is None


def test_validate_compute_rejects_invalid() -> None:
    # Not a string.
    assert pv.validate_compute(123, None) is not None
    # Empty / whitespace-only.
    assert pv.validate_compute("", None) is not None
    assert pv.validate_compute("   ", None) is not None
    # Too long.
    too_long = "x" * (pv.DEFAULT_COMMAND_LIMIT + 1)
    assert pv.validate_compute(too_long, None) is not None
    # Timeout edge cases.
    assert pv.validate_compute("x", True) is not None  # bool, not a second-count
    assert pv.validate_compute("x", 2.5) is not None  # non-integer
    assert pv.validate_compute("x", 0) is not None
    assert pv.validate_compute("x", -3) is not None
    assert pv.validate_compute("x", pv.MAX_TIMEOUT_SECONDS + 1) is not None


def test_validate_compute_respects_custom_bounds() -> None:
    # The tool passes its configured caps; the pure fn must honor them.
    assert pv.validate_compute("ok", None, max_command_len=4, max_timeout=9) is None
    assert pv.validate_compute("toolong", None, max_command_len=4) is not None
    assert pv.validate_compute("ok", 99, max_timeout=10) is not None


def test_compute_session_id_is_stable_and_valid() -> None:
    # AC.7: ``chat-<uid-hex>`` derived from the session's UUID is globally unique
    # and a valid Pyvisor session id (37 chars, matches the grammar, ≤64).
    for _ in range(20):
        u = uuid.uuid4()
        sid = pv.compute_session_id(u)
        assert sid == f"chat-{u.hex}"
        assert len(sid) == 37
        assert pv._PYVISOR_SESSION_RE.fullmatch(sid) is not None
        assert len(sid) <= 64
    # Canonical (hyphenated) string form normalizes to the same id.
    u = uuid.uuid4()
    assert pv.compute_session_id(str(u)) == f"chat-{u.hex}"
    # Distinct uids never collide.
    assert pv.compute_session_id(uuid.uuid4()) != pv.compute_session_id(uuid.uuid4())


def test_write_file_max_content_len_is_exact() -> None:
    # A command at the derived cap fits under max_command_len; one char above it
    # is rejected (AC.4 / AC.7). cap is always a multiple of 3, so this is exact.
    for path, max_len in (("data.json", 8000), (".", 8000), ("x" * 80, 5000)):
        cap = pv.write_file_max_content_len(max_len, path)
        assert cap >= 0
        at_cap = pv.build_write_command(path, "a" * cap)
        assert len(at_cap) <= max_len
        over = pv.build_write_command(path, "a" * (cap + 1))
        assert len(over) > max_len


def test_write_file_cap_zero_when_wrapper_exceeds_bound() -> None:
    # A bound smaller than the fixed wrapper overhead cannot carry any content.
    assert pv.write_file_max_content_len(5, "a/b/c/d/e/f.txt") == 0


def test_build_write_command_base64_roundtrip() -> None:
    content = 'hello "$world"\nline2\n{json: "esc \\" quote"}'
    cmd = pv.build_write_command("out.txt", content)
    assert "mkdir -p" in cmd and 'base64 -d > "$path"' in cmd
    assert "current=0" in cmd and "-le 10000000" in cmd
    b64 = cmd.split("| base64 -d")[0].split("'")[-2]
    assert base64.b64decode(b64).decode("utf-8") == content


async def _artifact_bytes() -> AsyncIterator[bytes]:
    yield b'{"id":1,"amount":"-4.50"}\n'
    yield b'{"id":2,"amount":"2.00"}\n'


async def test_upload_input_file_streams_and_verifies_bytes() -> None:
    content = b'{"id":1,"amount":"-4.50"}\n{"id":2,"amount":"2.00"}\n'
    commands: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        commands.append(json.loads(request.content)["command"])
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "exit_code": 0,
                "stdout": {"text": "", "truncated": False},
                "stderr": {"text": "", "truncated": False},
            },
        )

    upload = pv.InputFileUpload(
        filename="ledger_0123456789abcdef0123456789abcdef.jsonl",
        row_count=1,
        content=_artifact_bytes(),
    )
    metadata = await _client(handler).upload_input_file("chat7", upload, max_bytes=100)
    assert (
        metadata.path
        == "/workspace/inputs/ledger_0123456789abcdef0123456789abcdef.jsonl"
    )
    assert metadata.byte_count == len(content)
    assert metadata.sha256 == hashlib.sha256(content).hexdigest()
    assert any(
        base64.b64encode(content).decode("ascii") in command for command in commands
    )
    assert any("sha256sum" in command and "mv --" in command for command in commands)
    assert all(".manifest" not in command for command in commands)


async def test_upload_input_file_enforces_size_limit() -> None:
    async def content() -> AsyncIterator[bytes]:
        yield b"too long"

    upload = pv.InputFileUpload(
        filename="ledger_0123456789abcdef0123456789abcdef.jsonl",
        row_count=1,
        content=content(),
    )

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "exit_code": 0,
                "stdout": {"text": "", "truncated": False},
                "stderr": {"text": "", "truncated": False},
            },
        )

    with pytest.raises(pv.PyvisorValidationError, match="byte limit"):
        await _client(handler).upload_input_file("chat7", upload, max_bytes=2)


async def test_concurrent_publications_for_one_session_are_serialized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    active = 0
    peak = 0
    order: list[str] = []

    async def fake_upload(self, session_id, upload, **kwargs):
        nonlocal active, peak
        order.append(upload.filename)
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        return pv.InputFileMetadata(
            path=f"/workspace/inputs/{upload.filename}",
            row_count=upload.row_count,
            byte_count=0,
            sha256=hashlib.sha256(b"").hexdigest(),
        )

    monkeypatch.setattr(
        pv.PyvisorClient, "_upload_input_file_uncoordinated", fake_upload
    )
    client = object.__new__(pv.PyvisorClient)
    uploads = [
        pv.InputFileUpload(
            filename=f"ledger_{index:032x}.jsonl", row_count=0, content=_empty_bytes()
        )
        for index in range(8)
    ]
    await asyncio.gather(
        *(
            client.upload_input_file("same-chat", upload, max_bytes=1)
            for upload in uploads
        )
    )
    assert peak == 1
    assert order == [upload.filename for upload in uploads]


async def test_different_sessions_publish_independently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    both_active = asyncio.Event()
    release = asyncio.Event()
    active = 0

    async def fake_upload(self, session_id, upload, **kwargs):
        nonlocal active
        active += 1
        if active == 2:
            both_active.set()
        await release.wait()
        return pv.InputFileMetadata(
            path=f"/workspace/inputs/{upload.filename}",
            row_count=0,
            byte_count=0,
            sha256=hashlib.sha256(b"").hexdigest(),
        )

    monkeypatch.setattr(
        pv.PyvisorClient, "_upload_input_file_uncoordinated", fake_upload
    )
    client = object.__new__(pv.PyvisorClient)
    first = pv.InputFileUpload(
        "ledger_00000000000000000000000000000101.jsonl", 0, _empty_bytes()
    )
    second = pv.InputFileUpload(
        "ledger_00000000000000000000000000000102.jsonl", 0, _empty_bytes()
    )
    tasks = [
        asyncio.create_task(client.upload_input_file("chat-a", first, max_bytes=1)),
        asyncio.create_task(client.upload_input_file("chat-b", second, max_bytes=1)),
    ]
    await asyncio.wait_for(both_active.wait(), timeout=1)
    release.set()
    await asyncio.gather(*tasks)


async def test_cancelled_publication_waiter_releases_queue_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def fake_upload(self, session_id, upload, **kwargs):
        entered.set()
        await release.wait()
        return pv.InputFileMetadata(
            path=f"/workspace/inputs/{upload.filename}",
            row_count=0,
            byte_count=0,
            sha256=hashlib.sha256(b"").hexdigest(),
        )

    monkeypatch.setattr(
        pv.PyvisorClient, "_upload_input_file_uncoordinated", fake_upload
    )
    client = object.__new__(pv.PyvisorClient)
    upload = pv.InputFileUpload(
        "ledger_00000000000000000000000000000201.jsonl", 0, _empty_bytes()
    )
    owner = asyncio.create_task(
        client.upload_input_file("chat-cancel", upload, max_bytes=1)
    )
    await entered.wait()
    waiter = asyncio.create_task(
        client.upload_input_file("chat-cancel", upload, max_bytes=1)
    )
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    release.set()
    await owner
    assert pv._PUBLICATION_WAITERS["chat-cancel"] == 0


async def test_publication_queue_wait_timeout_is_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def fake_upload(self, session_id, upload, **kwargs):
        entered.set()
        await release.wait()
        return pv.InputFileMetadata(
            path=f"/workspace/inputs/{upload.filename}",
            row_count=0,
            byte_count=0,
            sha256=hashlib.sha256(b"").hexdigest(),
        )

    monkeypatch.setattr(
        pv.PyvisorClient, "_upload_input_file_uncoordinated", fake_upload
    )
    monkeypatch.setattr(pv, "_PUBLICATION_QUEUE_TIMEOUT_SECONDS", 0.001)
    client = object.__new__(pv.PyvisorClient)
    upload = pv.InputFileUpload(
        "ledger_00000000000000000000000000000202.jsonl", 0, _empty_bytes()
    )
    owner = asyncio.create_task(
        client.upload_input_file("chat-timeout", upload, max_bytes=1)
    )
    await entered.wait()
    with pytest.raises(pv.PyvisorBusyError, match="wait timed out"):
        await client.upload_input_file("chat-timeout", upload, max_bytes=1)
    release.set()
    await owner
    assert pv._PUBLICATION_WAITERS["chat-timeout"] == 0


async def test_model_command_is_observably_busy_during_publication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def fake_upload(self, session_id, upload, **kwargs):
        entered.set()
        await release.wait()
        return pv.InputFileMetadata(
            path=f"/workspace/inputs/{upload.filename}",
            row_count=0,
            byte_count=0,
            sha256=hashlib.sha256(b"").hexdigest(),
        )

    monkeypatch.setattr(
        pv.PyvisorClient, "_upload_input_file_uncoordinated", fake_upload
    )
    client = object.__new__(pv.PyvisorClient)
    upload = pv.InputFileUpload(
        "ledger_00000000000000000000000000000301.jsonl", 0, _empty_bytes()
    )
    publication = asyncio.create_task(
        client.upload_input_file("chat-race", upload, max_bytes=1)
    )
    await entered.wait()
    with pytest.raises(pv.PyvisorBusyError, match="publishing"):
        await client.run("chat-race", "echo model", 30)
    release.set()
    await publication


async def _empty_bytes() -> AsyncIterator[bytes]:
    if False:
        yield b""


# ---- client: run + poll + error mapping (mock transport) --------------------


def _client(
    handler: object,
    *,
    poll_deadline: float = pv.POLL_DEADLINE_SECONDS,
    poll_interval: float = pv.POLL_INTERVAL_SECONDS,
) -> pv.PyvisorClient:
    transport = httpx.MockTransport(handler)  # type: ignore[arg-type]
    return pv.PyvisorClient(
        "https://pv.test",
        client=httpx.AsyncClient(transport=transport),
        poll_deadline=poll_deadline,
        poll_interval=poll_interval,
    )


async def test_run_completed_returns_result() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/v1/sessions/chat7/jobs"
        return httpx.Response(
            200,
            json={
                "session_id": "chat7",
                "job_id": "j1",
                "status": "completed",
                "exit_code": 0,
                "stdout": {"text": "3\n", "truncated": False},
                "stderr": {"text": "", "truncated": False},
            },
        )

    result = await _client(handler).run("chat7", "print(1+1)", 30)
    assert result.status == "completed"
    assert result.exit_code == 0
    assert result.stdout == "3\n"
    assert result.stderr == ""
    assert result.truncated is False
    assert result.ok is True


async def test_run_202_running_then_poll_to_terminal() -> None:
    polls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                202,
                json={
                    "session_id": "chat7",
                    "job_id": "j9",
                    "status": "running",
                },
            )
        # GET poll: running once, then completed.
        polls["n"] += 1
        if polls["n"] == 1:
            return httpx.Response(
                200,
                json={
                    "session_id": "chat7",
                    "job_id": "j9",
                    "status": "running",
                },
            )
        return httpx.Response(
            200,
            json={
                "session_id": "chat7",
                "job_id": "j9",
                "status": "completed",
                "exit_code": 3,
                "stdout": {"text": "", "truncated": False},
                "stderr": {"text": "boom\n", "truncated": True},
            },
        )

    result = await _client(handler, poll_interval=0.0).run("chat7", "sleep 1", 30)
    assert result.status == "completed"
    assert result.exit_code == 3
    assert result.stderr == "boom\n"
    assert result.truncated is True
    assert result.ok is True  # completed (ran to a finish), even with a non-zero exit


async def test_run_running_never_finishes_raises_poll_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                202,
                json={"session_id": "chat7", "job_id": "j9", "status": "running"},
            )
        return httpx.Response(
            200,
            json={"session_id": "chat7", "job_id": "j9", "status": "running"},
        )

    client = _client(handler, poll_deadline=0.0, poll_interval=0.0)
    with pytest.raises(pv.PyvisorPollTimedOutError):
        await client.run("chat7", "sleep 100", 30)


async def test_run_terminal_non_completed_statuses_parsed() -> None:
    async def run_status(status: str) -> pv.ComputeResult:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "session_id": "chat7",
                    "job_id": "j1",
                    "status": status,
                    "exit_code": None,
                    "stdout": {"text": "o", "truncated": False},
                    "stderr": {"text": "e", "truncated": False},
                },
            )

        return await _client(handler).run("chat7", "x", 30)

    assert (await run_status("timed_out")).status == "timed_out"
    assert (await run_status("cancelled")).status == "cancelled"
    assert (await run_status("runtime_error")).status == "runtime_error"


async def test_http_error_mapping() -> None:
    async def run_with(status: int) -> type[pv.PyvisorError]:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, json={"error": {"code": "x"}})

        client = _client(handler)
        try:
            await client.run("chat7", "x", 30)
        except pv.PyvisorError as exc:
            return type(exc)
        raise AssertionError(f"expected a PyvisorError for status {status}")

    assert await run_with(409) is pv.PyvisorBusyError
    assert await run_with(404) is pv.PyvisorNotFoundError
    assert await run_with(400) is pv.PyvisorValidationError
    assert await run_with(422) is pv.PyvisorValidationError
    assert await run_with(500) is pv.PyvisorUnavailableError
    assert await run_with(503) is pv.PyvisorUnavailableError


async def test_network_error_is_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    client = _client(handler)
    with pytest.raises(pv.PyvisorUnavailableError):
        await client.run("chat7", "x", 30)


async def test_non_json_ok_response_is_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not json")

    client = _client(handler)
    with pytest.raises(pv.PyvisorUnavailableError):
        await client.run("chat7", "x", 30)


async def test_poll_http_error_propagates() -> None:
    polls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                202,
                json={"session_id": "chat7", "job_id": "j9", "status": "running"},
            )
        polls["n"] += 1
        if polls["n"] == 1:
            return httpx.Response(
                200,
                json={"session_id": "chat7", "job_id": "j9", "status": "running"},
            )
        return httpx.Response(409, json={"error": {"code": "busy"}})

    client = _client(handler, poll_interval=0.0)
    with pytest.raises(pv.PyvisorBusyError):
        await client.run("chat7", "x", 30)


def test_pyvisor_error_inherits_code_and_message() -> None:
    exc = pv.PyvisorBusyError("busy one job per session")
    assert exc.code == "pyvisor_busy"
    assert exc.message == "busy one job per session"
    assert str(exc) == "busy one job per session"


async def test_run_running_without_job_id_raises_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            202,
            json={"session_id": "chat7", "status": "running"},  # no job_id
        )

    client = _client(handler)
    with pytest.raises(pv.PyvisorUnavailableError):
        await client.run("chat7", "x", 30)


async def test_network_error_during_poll_is_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                202,
                json={"session_id": "chat7", "job_id": "j9", "status": "running"},
            )
        raise httpx.ConnectError("poll boom")

    client = _client(handler)
    with pytest.raises(pv.PyvisorUnavailableError):
        await client.run("chat7", "x", 30)


async def test_non_json_poll_response_falls_through() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                202,
                json={"session_id": "chat7", "job_id": "j9", "status": "running"},
            )
        return httpx.Response(200, text="not-json")

    client = _client(handler, poll_deadline=0.0, poll_interval=0.0)
    with pytest.raises(pv.PyvisorPollTimedOutError):
        await client.run("chat7", "x", 30)
