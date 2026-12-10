"""The backend end of the Electron sandbox channel (#0403).

The shell hands the backend an inherited descriptor: a socket pair on macOS and
Linux, an overlapped pipe on Windows. These tests stand in for the shell on the
other end and pin how the backend opens, keeps and loses that channel.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.config import Settings
from app.sandbox_contract import SandboxUnavailableError
from app.sandbox_hosts import PREFIX, ElectronChannelHost

TOKEN = "launch-token"
LIMIT = 16 * 1024 * 1024
JOB: dict[str, Any] = {
    "files": {},
    "code": "print(1)",
    "script": None,
    "args": [],
    "timeout_ms": 5_000,
    "output_cap": 1_000,
}


@dataclass
class Shell:
    """The shell's end of the channel."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter

    async def request(self) -> dict[str, Any]:
        line = await self.reader.readline()
        return cast("dict[str, Any]", json.loads(line))

    async def answer(self, request_id: int, result: dict[str, Any]) -> None:
        message = {"id": request_id, "ok": True, "result": result}
        self.writer.write(PREFIX + json.dumps(message).encode() + b"\n")
        await self.writer.drain()


def _host(fd: int, monkeypatch: pytest.MonkeyPatch) -> ElectronChannelHost:
    monkeypatch.setenv("MIDINERO_DESKTOP_TOKEN", TOKEN)
    return ElectronChannelHost(cast("Settings", SimpleNamespace(sandbox_channel_fd=fd)))


if sys.platform == "win32":
    import msvcrt
    from asyncio import windows_utils

    async def _pair() -> tuple[int, Shell]:
        # What Node's `'overlapped'` stdio entry gives the child: one end of a
        # duplex pipe opened for overlapped I/O, as an inheritable CRT fd.
        shell_end, backend_end = windows_utils.pipe(
            duplex=True, overlapped=(True, True)
        )
        os.set_handle_inheritable(backend_end, True)
        fd = msvcrt.open_osfhandle(backend_end, 0)
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader(limit=LIMIT, loop=loop)
        protocol = asyncio.StreamReaderProtocol(reader, loop=loop)
        transport = loop._make_duplex_pipe_transport(  # type: ignore[attr-defined]
            windows_utils.PipeHandle(shell_end), protocol
        )
        return fd, Shell(
            reader, asyncio.StreamWriter(transport, protocol, reader, loop)
        )

else:

    async def _pair() -> tuple[int, Shell]:
        shell_end, backend_end = socket.socketpair()
        backend_end.set_inheritable(True)
        reader, writer = await asyncio.open_connection(sock=shell_end, limit=LIMIT)
        return backend_end.detach(), Shell(reader, writer)


@pytest.fixture
async def channel(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[ElectronChannelHost, Shell]]:
    fd, shell = await _pair()
    host = _host(fd, monkeypatch)
    yield host, shell
    if host._writer is not None:
        host._writer.close()
    elif host._pipe is not None:
        host._pipe.close()
    elif host._socket is not None:
        host._socket.close()
    else:
        os.close(fd)
    shell.writer.close()
    await asyncio.sleep(0.05)


async def test_a_job_crosses_the_channel_with_the_launch_token(
    channel: tuple[ElectronChannelHost, Shell],
) -> None:
    host, shell = channel
    job = asyncio.create_task(host.run("chat-1", JOB))
    request = await asyncio.wait_for(shell.request(), 5)
    assert request["type"] == "run"
    assert request["token"] == TOKEN
    assert request["session"] == "chat-1"
    await shell.answer(request["id"], {"status": "ok", "stdout": "1\n"})
    assert await asyncio.wait_for(job, 5) == {"status": "ok", "stdout": "1\n"}


async def test_large_messages_cross_both_ways(
    channel: tuple[ElectronChannelHost, Shell],
) -> None:
    host, shell = channel
    payload = "x" * (4 * 1024 * 1024)
    job = asyncio.create_task(host.run("chat-1", {**JOB, "code": payload}))
    request = await asyncio.wait_for(shell.request(), 10)
    assert request["code"] == payload
    await shell.answer(request["id"], {"stdout": payload})
    assert (await asyncio.wait_for(job, 10))["stdout"] == payload


async def test_the_shell_dying_mid_job_fails_the_job(
    channel: tuple[ElectronChannelHost, Shell],
) -> None:
    host, shell = channel
    job = asyncio.create_task(host.run("chat-1", JOB))
    await asyncio.wait_for(shell.request(), 5)
    shell.writer.close()
    with pytest.raises(SandboxUnavailableError):
        await asyncio.wait_for(job, 5)


async def test_a_claimed_channel_is_not_inherited(
    channel: tuple[ElectronChannelHost, Shell],
) -> None:
    host, _ = channel
    fd = host._fd
    host.claim()
    host.claim()  # idempotent: the lifespan claims, then the first job connects
    if sys.platform == "win32":
        # The CRT fd is gone; only a non-inheritable duplicate remains.
        with pytest.raises(OSError):
            os.fstat(fd)
        assert not os.get_handle_inheritable(host._pipe.handle)
    else:
        assert not os.get_inheritable(fd)


if sys.platform == "win32":

    def test_a_loop_without_overlapped_pipes_is_refused(
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def attempt() -> None:
            shell_end, backend_end = windows_utils.pipe(
                duplex=True, overlapped=(True, True)
            )
            fd = msvcrt.open_osfhandle(backend_end, 0)
            try:
                await _host(fd, monkeypatch).run("chat-1", JOB)
            finally:
                os.close(fd)
                windows_utils.PipeHandle(shell_end).close()

        with pytest.raises(SandboxUnavailableError, match="Proactor"):
            asyncio.run(attempt(), loop_factory=asyncio.SelectorEventLoop)
