"""The compute hosts that run the Pyodide harness (#0401, #0403).

The backend owns each chat's sandbox folder; a host only computes. It receives
the workspace files and the code, and returns stdout, stderr, the exit status
and the changed files. Two hosts speak the same JSON-lines protocol
(``sandbox/host-deno.mjs`` documents it):

* **Electron** (#0403) — a hidden, sandboxed renderer the desktop shell owns.
  The shell hands the backend one end of a channel as an inherited file
  descriptor (``MIDINERO_SANDBOX_CHANNEL_FD``); nothing else can reach it. It
  is a socket pair on macOS and Linux and an overlapped pipe on Windows.
* **Deno** (#0401) — a subprocess with no permission to reach the network,
  write files, spawn processes, read the environment, load native code or
  query the system, and reading only the worker and the vendored Pyodide.

Electron is preferred when its channel is present. Availability is computed
from what is installed, never stored (#0398).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import socket
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from app import console
from app.config import Settings
from app.sandbox_contract import SandboxUnavailableError

log = logging.getLogger(__name__)

PREFIX = b"midinero "
#: A whole workspace crosses the channel as one base64 line.
STREAM_LIMIT = 512 * 1024 * 1024
#: Extra wall-clock beyond a job's timeout before the backend gives up on a
#: host: the harness's own grace period plus interpreter start-up.
HARD_DEADLINE_MARGIN_SECONDS = 45.0
_REPO_SANDBOX = Path(__file__).resolve().parents[2] / "sandbox"


@dataclass(frozen=True)
class HostStatus:
    """Whether a local host can run the harness, and which one."""

    available: bool
    kind: str | None
    reason: str | None


class ComputeHost(Protocol):
    kind: str

    async def info(self) -> dict[str, Any]: ...

    async def run(self, session_key: str, job: dict[str, Any]) -> dict[str, Any]: ...

    async def close(self) -> None: ...


def sandbox_directory(settings: Settings) -> Path:
    """Where the harness and its vendored files are."""
    configured = getattr(settings, "sandbox_dir", "")
    return Path(configured) if configured else _REPO_SANDBOX


def deno_executable(settings: Settings) -> Path:
    configured = getattr(settings, "sandbox_deno", "")
    if configured:
        return Path(configured)
    executable = "deno.exe" if sys.platform == "win32" else "deno"
    return sandbox_directory(settings) / "vendor" / "deno" / executable


def deno_command(settings: Settings) -> list[str]:
    """The Deno host's exact command: every permission flag is deliberate."""
    directory = sandbox_directory(settings)
    readable = ",".join(
        [str(directory / "worker.mjs"), str(directory / "vendor" / "pyodide")]
    )
    return [
        str(deno_executable(settings)),
        "run",
        "--no-prompt",
        "--no-config",
        "--no-lock",
        "--no-remote",
        f"--allow-read={readable}",
        "--v8-flags=--max-old-space-size="
        f"{getattr(settings, 'sandbox_deno_max_heap_mb', 1024)}",
        str(directory / "host-deno.mjs"),
    ]


def host_status(settings: Settings) -> HostStatus:
    """Which local host would run a job now, or why none can."""
    if getattr(settings, "sandbox_channel_fd", -1) >= 0:
        return HostStatus(available=True, kind="electron", reason=None)
    directory = sandbox_directory(settings)
    if not (directory / "vendor" / "pyodide" / "pyodide.mjs").is_file():
        return HostStatus(
            available=False,
            kind=None,
            reason=(
                "The local sandbox's Pyodide files are not installed; run "
                "`make sandbox-fetch` (the desktop app and the container image "
                "include them)."
            ),
        )
    if not deno_executable(settings).is_file():
        return HostStatus(
            available=False,
            kind=None,
            reason=(
                "The local sandbox's Deno host is not installed; run "
                "`make sandbox-fetch`."
            ),
        )
    return HostStatus(available=True, kind="deno", reason=None)


class _JsonLineHost:
    """One request at a time over a pair of streams carrying `midinero ` lines."""

    kind = "unknown"

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._next_id = 0
        self._info: dict[str, Any] | None = None

    async def _connect(self) -> None:
        raise NotImplementedError

    async def _reset(self) -> None:
        """Drop the connection after a failure; the next request reconnects."""
        writer, self._writer, self._reader = self._writer, None, None
        if writer is not None:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    def _extra(self) -> dict[str, Any]:
        return {}

    async def _request(
        self, payload: dict[str, Any], deadline: float
    ) -> dict[str, Any]:
        if self._reader is None or self._writer is None:
            await self._connect()
        assert self._reader is not None and self._writer is not None
        self._next_id += 1
        request_id = self._next_id
        line = json.dumps({**payload, **self._extra(), "id": request_id})
        try:
            self._writer.write(line.encode() + b"\n")
            await self._writer.drain()
            async with asyncio.timeout(deadline):
                while True:
                    raw = await self._reader.readline()
                    if not raw:
                        raise SandboxUnavailableError(
                            f"the {self.kind} sandbox host closed its channel"
                        )
                    if not raw.startswith(PREFIX):
                        continue
                    message = json.loads(raw[len(PREFIX) :])
                    if message.get("id") == request_id:
                        break
        except TimeoutError as exc:
            await self._reset()
            raise SandboxUnavailableError(
                f"the {self.kind} sandbox host did not answer in time and was restarted"
            ) from exc
        except (OSError, ValueError) as exc:
            await self._reset()
            raise SandboxUnavailableError(
                f"the {self.kind} sandbox host failed: {exc}"
            ) from exc
        if not message.get("ok"):
            raise SandboxUnavailableError(
                f"the {self.kind} sandbox host refused the job: {message.get('error')}"
            )
        return dict(message)

    async def info(self) -> dict[str, Any]:
        async with self._lock:
            if self._info is None:
                message = await self._request(
                    {"type": "info"}, HARD_DEADLINE_MARGIN_SECONDS * 2
                )
                self._info = {**message["info"], "host": self.kind}
            return self._info

    async def run(self, session_key: str, job: dict[str, Any]) -> dict[str, Any]:
        async with self._lock:
            await self._before_run(session_key)
            deadline = job["timeout_ms"] / 1000 + HARD_DEADLINE_MARGIN_SECONDS
            message = await self._request(
                {"type": "run", "session": session_key, **job}, deadline
            )
            return dict(message["result"])

    async def _before_run(self, session_key: str) -> None:
        return None

    async def close(self) -> None:
        async with self._lock:
            await self._reset()


class DenoHost(_JsonLineHost):
    """The permission-less Deno subprocess (#0401).

    One warm process serves the chat in use; a job for another chat starts a
    fresh one, so no interpreter state crosses chats. A process that misses
    its hard deadline is killed and replaced on the next job.
    """

    kind = "deno"

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self._settings = settings
        self._process: asyncio.subprocess.Process | None = None
        self._session: str | None = None
        self._drain: asyncio.Task[None] | None = None

    async def _connect(self) -> None:
        if sys.platform == "win32":
            # Windows gives each user a temp directory and has no numeric uid.
            cache_name = "midinero-deno"
            system_root = os.environ.get("SYSTEMROOT", r"C:\Windows")
            environment = {
                "SystemRoot": system_root,
                "PATH": str(Path(system_root) / "System32"),
            }
        else:
            cache_name = f"midinero-deno-{os.getuid()}"
            environment = {"PATH": "/usr/bin:/bin"}
        cache = Path(tempfile.gettempdir()) / cache_name
        cache.mkdir(mode=0o700, exist_ok=True)
        environment.update(
            {
                "HOME": str(cache),
                "DENO_DIR": str(cache),
                "DENO_NO_UPDATE_CHECK": "1",
                "NO_COLOR": "1",
            }
        )
        self._process = await asyncio.create_subprocess_exec(
            *deno_command(self._settings),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=environment,
            limit=STREAM_LIMIT,
            **console.NO_WINDOW,
        )
        self._reader = self._process.stdout
        assert self._process.stdin is not None
        self._writer = self._process.stdin
        self._drain = asyncio.create_task(self._drain_stderr(self._process))

    @staticmethod
    async def _drain_stderr(process: asyncio.subprocess.Process) -> None:
        assert process.stderr is not None
        while line := await process.stderr.readline():
            log.debug("sandbox host: %s", line.decode(errors="replace").rstrip())

    async def _reset(self) -> None:
        process, self._process = self._process, None
        self._reader = None
        self._writer = None
        self._session = None
        if process is not None and process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            with contextlib.suppress(Exception):
                await process.wait()
        if self._drain is not None:
            self._drain.cancel()
            self._drain = None

    async def _before_run(self, session_key: str) -> None:
        if self._process is not None and self._process.returncode is not None:
            await self._reset()
        if self._session is not None and self._session != session_key:
            await self._reset()
        self._session = session_key


class ElectronChannelHost(_JsonLineHost):
    """The hidden Electron renderer, reached through an inherited channel (#0403)."""

    kind = "electron"

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self._fd = settings.sandbox_channel_fd
        self._token = os.environ.get("MIDINERO_DESKTOP_TOKEN", "")
        self._socket: socket.socket | None = None
        self._pipe: Any = None

    def _extra(self) -> dict[str, Any]:
        return {"token": self._token}

    def claim(self) -> None:
        """Take the channel out of reach of every process the backend starts."""
        if sys.platform == "win32":
            self._claim_pipe()
        elif self._socket is None:
            self._socket = socket.socket(fileno=self._fd)
            self._socket.set_inheritable(False)

    if sys.platform == "win32":

        def _claim_pipe(self) -> None:
            # A duplicate replaces the CRT fd, so closing one cannot close the
            # other; neither copy is inheritable.
            if self._pipe is not None:
                return
            import _winapi
            import msvcrt
            from asyncio.windows_utils import PipeHandle

            handle = msvcrt.get_osfhandle(self._fd)
            os.set_handle_inheritable(handle, False)
            process = _winapi.GetCurrentProcess()
            duplicate = _winapi.DuplicateHandle(
                process, handle, process, 0, False, _winapi.DUPLICATE_SAME_ACCESS
            )
            os.close(self._fd)
            self._pipe = PipeHandle(duplicate)

        async def _connect(self) -> None:
            loop = asyncio.get_running_loop()
            # Only the Proactor loop does overlapped pipe I/O; on any other the
            # first read would never complete.
            if not isinstance(loop, asyncio.ProactorEventLoop):
                raise SandboxUnavailableError(
                    "the electron sandbox channel needs the Proactor event loop "
                    f"on Windows, not {type(loop).__name__}"
                )
            self._claim_pipe()
            reader = asyncio.StreamReader(limit=STREAM_LIMIT, loop=loop)
            protocol = asyncio.StreamReaderProtocol(reader, loop=loop)
            # The method `create_pipe_connection` uses; a Windows test pins it.
            transport = loop._make_duplex_pipe_transport(self._pipe, protocol)
            self._reader = reader
            self._writer = asyncio.StreamWriter(transport, protocol, reader, loop)

    else:

        async def _connect(self) -> None:
            self.claim()
            self._reader, self._writer = await asyncio.open_connection(
                sock=self._socket, limit=STREAM_LIMIT
            )

    async def _reset(self) -> None:
        # The channel is the only way to the shell; it is kept, and a late
        # answer to an abandoned request is skipped by its id.
        return None


_HOST: ComputeHost | None = None


def current_host(settings: Settings) -> ComputeHost | None:
    """The process-wide host for the available kind, created on first use."""
    global _HOST
    status = host_status(settings)
    if not status.available:
        return None
    if _HOST is None or _HOST.kind != status.kind:
        _HOST = (
            ElectronChannelHost(settings)
            if status.kind == "electron"
            else DenoHost(settings)
        )
    return _HOST


def claim_channel(settings: Settings) -> None:
    """Make the shell's channel non-inheritable at startup (the lifespan calls this)."""
    host = current_host(settings)
    if isinstance(host, ElectronChannelHost):
        try:
            host.claim()
        except OSError:
            log.exception("the electron sandbox channel could not be claimed")


async def shutdown() -> None:
    """Stop the host process, if one is running (the app's lifespan calls this)."""
    global _HOST
    host, _HOST = _HOST, None
    if host is not None:
        await host.close()
