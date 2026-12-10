"""Pyvisor sandbox client for the agent's four shell-like filesystem tools.

Pyvisor (https://pyvisor.*.ts.net, repo ``~/code/pyvisor``) is a durable,
containerized sandbox service that runs AI-agent-authored Python/bash commands
inside per-session gVisor sandboxes. This module is the backend's read-only
client for that service and the pure bounds that gate every execution. The
agent interacts with each sandbox as a **durable working directory** through
four tools — ``list_dir``, ``read_file``, ``write_file``, ``run_bash_cmd`` —
each of which constructs a short bash command and runs it here.

Security posture (see ``docs/architecture.md``):
  * The sandbox has **no network access** and drops privileges, so code the
    agent authors cannot exfiltrate data over the network.
  * The backend owns the HTTP call and bounds it hard: command length, job
    timeout, and a wall-clock poll deadline. These limits are server-side and
    cannot be raised by the model.
  * Each chat session maps to **one globally-unique Pyvisor session**
    (``chat-<uid>``, derived from the session's UUID) so the same sandbox is
    reused across turns (durable filesystem) instead of spinning up a container
    per tool call — see the resource note in the issue.
  * Execution is **autonomous** (no per-run human approval; an operator
    decision). Private data only reaches the sandbox if the model puts it in
    the command string, and the sandbox cannot send it anywhere.

Money/data discipline for the model lives in the agent persona
(:data:`app.agent.CHAT_SYSTEM_PROMPT_DATA`) and the tool docstring: amounts are
exact decimal strings, never binary floats; structured output goes to stdout as
JSON; ``exit_code``/``stderr`` are the first places to look on failure.

The API contract mirrored here is ``docs/design/api.md`` in the Pyvisor repo:
``POST /v1/sessions/{session_id}/jobs`` (run), ``GET .../jobs/{job_id}`` (poll),
and ``POST .../jobs/{job_id}/cancel``. Responses are self-describing with
``status`` in ``{running, completed, timed_out, cancelled, runtime_error}``,
separate ``stdout``/``stderr``, ``exit_code``, and truncation metadata. HTTP
mapping: ``400``/``422`` invalid request, ``404`` unknown session/job, ``409``
busy (one live job per session), ``500``/``503`` runtime failure.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import re
import shlex
import uuid
from collections import defaultdict
from collections.abc import AsyncIterable
from dataclasses import dataclass
from typing import Any

import httpx

from app.sandbox_contract import (
    TERMINAL_STATUSES,
    ComputeResult,
    SandboxBusyError,
    SandboxError,
    SandboxNotFoundError,
    SandboxPollTimedOutError,
    SandboxUnavailableError,
    SandboxValidationError,
)
from app.sandbox_inputs import INPUT_DIRECTORY, InputFileMetadata, validate_input_path

# ---- hard bounds (server-side; the model cannot raise these) ----------------

# Maximum length (chars) of a submitted command. Bounded so a model can't
# stuff an unbounded payload into the sandbox.
DEFAULT_COMMAND_LIMIT = 8000

# Client-side clip for the ``read_file`` tool: a file longer than this (in
# chars) is truncated before it is returned to the model, with ``truncated``
# set and guidance to read specific parts via ``run_bash_cmd``. Server-side,
# Pyvisor may truncate any stream on its own output cap — this bound is the
# tool's deterministic clip and is independent of Pyvisor's cap.
DEFAULT_READ_FILE_MAX_CHARS = 100_000

# Default job wall-clock timeout when the model omits ``timeout_seconds``.
DEFAULT_TIMEOUT_SECONDS = 30

# Upper bound for ``timeout_seconds``. Pyvisor's own max may be higher; we
# clamp to this so a single job can never consume the sandbox indefinitely.
MAX_TIMEOUT_SECONDS = 120
DEFAULT_MAX_FILE_BYTES = 10_000_000

# Overall wall-clock budget for the run + poll of one tool call. Even a job
# Pyvisor considers "running" must resolve within this, so a wedged sandbox or
# silent loss of the runtime can never block a chat turn forever.
POLL_DEADLINE_SECONDS = 120.0

# How often to re-poll a still-running job.
POLL_INTERVAL_SECONDS = 0.25

# Pyvisor session ids must match ``^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$``.
_PYVISOR_SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

# Terminal job statuses Pyvisor may return.
_TERMINAL_STATUSES = TERMINAL_STATUSES

# Statuses that mean the job never produced a finite result.
_NON_SUCCESS_STATUSES = frozenset({"timed_out", "cancelled", "runtime_error"})

# Backend-authored publications share Pyvisor's one-live-job slot. Coordinate
# them process-wide because overlapping HTTP chat requests build distinct
# client instances for the same durable sandbox session.
_PUBLICATION_LOCKS: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
_PUBLICATION_WAITERS: defaultdict[str, int] = defaultdict(int)
_MAX_PUBLICATION_QUEUE_DEPTH = 32
_PUBLICATION_QUEUE_TIMEOUT_SECONDS = 120.0

__all__ = [
    "DEFAULT_COMMAND_LIMIT",
    "DEFAULT_READ_FILE_MAX_CHARS",
    "DEFAULT_TIMEOUT_SECONDS",
    "MAX_TIMEOUT_SECONDS",
    "DEFAULT_MAX_FILE_BYTES",
    "POLL_DEADLINE_SECONDS",
    "POLL_INTERVAL_SECONDS",
    "ComputeResult",
    "PyvisorError",
    "PyvisorBusyError",
    "PyvisorNotFoundError",
    "PyvisorPollTimedOutError",
    "PyvisorUnavailableError",
    "PyvisorValidationError",
    "PyvisorClient",
    "InputFileUpload",
    "build_write_command",
    "compute_session_id",
    "validate_compute",
    "write_file_max_content_len",
]


class PyvisorError(SandboxError):
    """Base error for any Pyvisor client failure.

    ``code`` is a short, stable token used in audit/tests; ``message`` is
    human-readable. Subclasses carry specific codes so the tool can tailor
    guidance to the model.
    """

    code = "pyvisor_error"


class PyvisorValidationError(PyvisorError, SandboxValidationError):
    """Pyvisor rejected the request (its own validation — client bounds first)."""

    code = "pyvisor_validation_error"


class PyvisorNotFoundError(PyvisorError, SandboxNotFoundError):
    """The session or job does not exist on the server (404)."""

    code = "pyvisor_not_found"


class PyvisorBusyError(PyvisorError, SandboxBusyError):
    """The session already has a live job (409) — one job per sandbox session."""

    code = "pyvisor_busy"


class PyvisorUnavailableError(PyvisorError, SandboxUnavailableError):
    """Network failure, non-2xx the client does not special-case, or a 5xx."""

    code = "pyvisor_unavailable"


class PyvisorPollTimedOutError(PyvisorError, SandboxPollTimedOutError):
    """A submitted job stayed ``running`` past the wall-clock poll deadline."""

    code = "pyvisor_poll_timeout"


@dataclass(frozen=True)
class InputFileUpload:
    """Backend-owned bytes for one generated sandbox input file.

    ``content`` is consumed exactly once by :meth:`PyvisorClient.upload_input_file`.
    It is deliberately an async byte stream so a future complete database read
    can publish in bounded batches without materializing its rows in model
    context or application memory.
    """

    filename: str
    row_count: int
    content: AsyncIterable[bytes]


def compute_session_id(uid: uuid.UUID | str) -> str:
    """The globally-unique Pyvisor session id for a chat session.

    ``chat-<hex>`` (37 chars) is derived from the chat session's UUID so the
    sandbox id can never collide across sessions, and the durable filesystem
    persists across turns in that one session. ``chat-<hex>`` is a valid Pyvisor
    session id (alphanumeric start, ``[A-Za-z0-9_-]`` thereafter, ≤ 64 chars);
    a canonical UUID's ``.hex`` is 32 lowercase hex digits.
    """
    hex_part = uid.replace("-", "").lower() if isinstance(uid, str) else uid.hex
    return f"chat-{hex_part}"


def write_file_max_content_len(
    max_command_len: int,
    path: str,
    *,
    append: bool = False,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> int:
    """Exact max content length (chars) one ``write_file`` command can carry.

    ``write_file`` embeds its content base64-encoded inside a single bash
    command (see :func:`build_write_command`), so the whole command must fit
    under ``max_command_len``. This returns the largest ``n`` such that the
    base64 pipe command for a ``path`` and ``n`` content chars stays under the
    bound. This is exact for single-byte text; the caller separately verifies
    the final UTF-8 command length for multi-byte text before it makes I/O.
    """
    # The fixed command portion includes byte-limit and parent-directory guards.
    # Binary-searching the generated command keeps this exact if its shell form
    # changes, while base64's length remains determined solely by byte count.
    lo, hi = 0, min(max_command_len, max_file_bytes)
    while lo < hi:
        candidate = (lo + hi + 1) // 2
        command = build_write_command(
            path,
            "x" * candidate,
            append=append,
            max_file_bytes=max_file_bytes,
        )
        if len(command) <= max_command_len:
            lo = candidate
        else:
            hi = candidate - 1
    return lo


def build_write_command(
    path: str,
    content: str,
    *,
    append: bool = False,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> str:
    """The bash command ``write_file`` runs to write ``content`` to ``path``.

    The content is base64-encoded and piped into ``base64 -d`` with a shell
    redirect, so arbitrary bytes (newlines, quotes, ``$``, spaces) decode
    correctly with no shell-quoting bugs. Parents are created. ``append=False``
    replaces the path; ``append=True`` appends one bounded chunk. The sandbox
    checks the final byte budget before either write proceeds.
    """
    b64 = base64.b64encode(content.encode("utf-8")).decode("ascii")
    quoted_path = shlex.quote(path)
    byte_count = len(content.encode("utf-8"))
    redirect = ">>" if append else ">"
    existing = '$(wc -c < "$path" 2>/dev/null || printf 0)' if append else "0"
    return (
        f'path={quoted_path}; parent=$(dirname -- "$path"); mkdir -p -- "$parent" && '
        f'current={existing}; test "$((current + {byte_count}))" -le {max_file_bytes} && '
        f"printf '%s' '{b64}' | base64 -d {redirect} \"$path\""
    )


def validate_compute(
    command: object,
    timeout_seconds: object,
    *,
    max_command_len: int = DEFAULT_COMMAND_LIMIT,
    default_timeout: int = DEFAULT_TIMEOUT_SECONDS,
    max_timeout: int = MAX_TIMEOUT_SECONDS,
) -> str | None:
    """Pure bounds check for one compute invocation; return an error or ``None``.

    Enforces everything the tool must reject *before* any request reaches the
    sandbox: a non-empty command within ``max_command_len``, and a
    ``timeout_seconds`` that is either absent (use ``default_timeout``) or an
    integer in ``[1, max_timeout]``. Pure (no I/O) for the derivation-doctrine
    unit tests.
    """
    if not isinstance(command, str):
        return "command must be a string"
    stripped = command.strip()
    if not stripped:
        return "command must not be empty"
    if len(command) > max_command_len:
        return f"command is too long ({len(command)} chars; max {max_command_len})"
    if timeout_seconds is None:
        return None
    if isinstance(timeout_seconds, bool):
        return "timeout_seconds must be an integer number of seconds"
    if not isinstance(timeout_seconds, int):
        return "timeout_seconds must be an integer number of seconds"
    if timeout_seconds < 1:
        return "timeout_seconds must be at least 1"
    if timeout_seconds > max_timeout:
        return f"timeout_seconds exceeds the maximum allowed ({max_timeout})"
    return None


def _parse_output(payload: Any) -> tuple[str, bool]:
    """Extract ``(text, truncated)`` from a Pyvisor stdout/stderr object."""
    if not isinstance(payload, dict):
        return "", False
    text = payload.get("text")
    truncated = payload.get("truncated")
    return (str(text) if text is not None else ""), bool(truncated)


def _parse_job(payload: dict[str, Any]) -> ComputeResult:
    """Turn one Pyvisor job response into a :class:`ComputeResult`."""
    status = str(payload.get("status") or "runtime_error")
    exit_code = payload.get("exit_code")
    stdout, stdout_truncated = _parse_output(payload.get("stdout"))
    stderr, stderr_truncated = _parse_output(payload.get("stderr"))
    return ComputeResult(
        status=status,
        exit_code=exit_code if isinstance(exit_code, int) else None,
        stdout=stdout,
        stderr=stderr,
        truncated=stdout_truncated or stderr_truncated,
        job_id=str(payload.get("job_id") or ""),
    )


class PyvisorClient:
    """Async HTTP client for the Pyvisor service.

    ``base_url`` is e.g. ``https://pyvisor.example.com`` with no trailing
    slash. ``client`` is an injectable ``httpx.AsyncClient`` (tests fake it, or
    swap transport); ``poll_deadline``/``poll_interval`` bound the run+poll.
    """

    # A process restart leaves no publication initiated by this backend alive.
    # Cleanup runs once per session, under a process-wide lock, so concurrent
    # new publications cannot remove each other's temporary file.

    def __init__(
        self,
        base_url: str,
        *,
        client: httpx.AsyncClient | None = None,
        poll_deadline: float = POLL_DEADLINE_SECONDS,
        poll_interval: float = POLL_INTERVAL_SECONDS,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._transport_client = client
        self._poll_deadline = poll_deadline
        self._poll_interval = poll_interval

    def _http(self) -> httpx.AsyncClient:
        return self._transport_client or httpx.AsyncClient(timeout=30.0)

    async def _post_job(
        self, session_id: str, command: str, timeout_seconds: int
    ) -> tuple[int, dict[str, Any]]:
        """POST a run and return ``(http_status, parsed_json)``."""
        url = f"{self._base_url}/v1/sessions/{session_id}/jobs"
        payload = {"command": command, "timeout_seconds": timeout_seconds}
        owns_client = self._transport_client is None
        http = self._http()
        try:
            resp = await http.post(url, json=payload)
        except httpx.HTTPError as exc:  # noqa: BLE001
            raise PyvisorUnavailableError(
                f"could not reach the compute service: {exc}"
            ) from exc
        finally:
            if owns_client:
                await http.aclose()
        try:
            data = resp.json()
        except ValueError as exc:  # noqa: BLE001
            data = {}
            if resp.status_code in (200, 202):
                raise PyvisorUnavailableError(
                    "the compute service returned a non-JSON response"
                ) from exc
        return resp.status_code, data

    async def _get_job(
        self, session_id: str, job_id: str
    ) -> tuple[int, dict[str, Any]]:
        """GET one job and return ``(http_status, parsed_json)``."""
        url = f"{self._base_url}/v1/sessions/{session_id}/jobs/{job_id}"
        owns_client = self._transport_client is None
        http = self._http()
        try:
            resp = await http.get(url)
        except httpx.HTTPError as exc:  # noqa: BLE001
            raise PyvisorUnavailableError(
                f"could not reach the compute service: {exc}"
            ) from exc
        finally:
            if owns_client:
                await http.aclose()
        try:
            data = resp.json()
        except ValueError:  # noqa: BLE001
            data = {}
        return resp.status_code, data

    def _raise_for_status(self, http_status: int, detail: str) -> None:
        """Map a non-2xx HTTP status to a typed :class:`PyvisorError`."""
        if http_status in (400, 413, 422):
            raise PyvisorValidationError(
                f"compute request was rejected: {detail or 'invalid request'}"
            )
        if http_status == 404:
            raise PyvisorNotFoundError("compute session or job was not found")
        if http_status == 409:
            raise PyvisorBusyError(
                "this session's compute sandbox is still busy with a previous "
                "job — retry in a moment"
            )
        raise PyvisorUnavailableError(
            f"the compute service failed with status {http_status}"
        )

    async def _poll_until_terminal(self, session_id: str, job_id: str) -> ComputeResult:
        """Poll a running job to a terminal state, bounded by a deadline."""
        deadline = asyncio.get_running_loop().time() + self._poll_deadline
        while True:
            await asyncio.sleep(self._poll_interval)
            http_status, data = await self._get_job(session_id, job_id)
            if http_status != 200:
                self._raise_for_status(http_status, str(data.get("error")))
            status = str(data.get("status") or "")
            if status in _TERMINAL_STATUSES:
                return _parse_job(data)
            if asyncio.get_running_loop().time() >= deadline:
                raise PyvisorPollTimedOutError(
                    "the compute job did not finish within the allowed time "
                    "and was abandoned"
                )

    async def run(
        self, session_id: str, command: str, timeout_seconds: int
    ) -> ComputeResult:
        """Run ``command`` in the sandbox session and wait for a terminal result.

        Returns a :class:`ComputeResult` for any terminal status (including
        ``timed_out``/``cancelled``/``runtime_error``); raises a typed
        :class:`PyvisorError` for transport, validation, busy, not-found, or
        poll-timeout failures.
        """
        # Model-authored work is never slipped between chunks of an atomic
        # backend publication. It remains autonomous but receives the same
        # observable busy outcome Pyvisor uses for an already-running job.
        if _PUBLICATION_LOCKS[session_id].locked():
            raise PyvisorBusyError(
                "this sandbox session is publishing an application input file"
            )
        return await self._run_uncoordinated(session_id, command, timeout_seconds)

    async def _run_uncoordinated(
        self, session_id: str, command: str, timeout_seconds: int
    ) -> ComputeResult:
        """Run one job; publication owns coordination when calling this seam."""
        http_status, data = await self._post_job(session_id, command, timeout_seconds)
        if http_status not in (200, 202):
            self._raise_for_status(http_status, str(data.get("error")))
        status = str(data.get("status") or "")
        if status == "running":
            job_id = str(data.get("job_id") or "")
            if not job_id:
                raise PyvisorUnavailableError(
                    "the compute service did not return a job id for a running job"
                )
            return await self._poll_until_terminal(session_id, job_id)
        return _parse_job(data)

    async def upload_input_file(
        self,
        session_id: str,
        upload: InputFileUpload,
        *,
        max_bytes: int,
        max_command_len: int = DEFAULT_COMMAND_LIMIT,
    ) -> InputFileMetadata:
        """Serialize one backend-authored publication for this sandbox session."""
        if _PUBLICATION_WAITERS[session_id] >= _MAX_PUBLICATION_QUEUE_DEPTH:
            raise PyvisorBusyError("sandbox input publication queue is full")
        lock = _PUBLICATION_LOCKS[session_id]
        _PUBLICATION_WAITERS[session_id] += 1
        acquired = False
        clock = asyncio.get_running_loop()
        queued_at = clock.time()
        try:
            try:
                await asyncio.wait_for(
                    lock.acquire(), timeout=_PUBLICATION_QUEUE_TIMEOUT_SECONDS
                )
                acquired = True
            except TimeoutError as exc:
                raise PyvisorBusyError(
                    "sandbox input publication queue wait timed out"
                ) from exc
            acquired_at = clock.time()
            metadata = await self._upload_input_file_uncoordinated(
                session_id,
                upload,
                max_bytes=max_bytes,
                max_command_len=max_command_len,
            )
            finished_at = clock.time()
            return metadata.model_copy(
                update={
                    "queue_wait_ms": round((acquired_at - queued_at) * 1000),
                    "upload_ms": round((finished_at - acquired_at) * 1000),
                }
            )
        finally:
            _PUBLICATION_WAITERS[session_id] -= 1
            if acquired:
                lock.release()

    async def _upload_input_file_uncoordinated(
        self,
        session_id: str,
        upload: InputFileUpload,
        *,
        max_bytes: int,
        max_command_len: int = DEFAULT_COMMAND_LIMIT,
    ) -> InputFileMetadata:
        """Stream an application input into the chat's neutral inputs directory.

        Pyvisor deliberately exposes only its job API.  Each job is generated
        here (never by the model), writes an opaque temporary path, and carries
        one bounded base64 chunk.  A final job verifies the SHA-256 and only
        then publishes the source and its manifest.  No fallback routes source
        bytes through a model-facing tool argument or result.
        """
        if _PYVISOR_SESSION_RE.fullmatch(session_id) is None:
            raise PyvisorValidationError("invalid compute session id")
        if max_bytes < 1:
            raise PyvisorValidationError("input file byte limit must be positive")
        if max_command_len < 1:
            raise PyvisorValidationError("input file command limit must be positive")
        if upload.row_count < 0:
            raise PyvisorValidationError("invalid input-file row count")
        observed_bytes = 0
        digest = hashlib.sha256()
        path = f"{INPUT_DIRECTORY}/{upload.filename}"
        validate_input_path(path)
        temporary_path = f"{path}.tmp"
        cap = min(
            _source_chunk_capacity(max_command_len, temporary_path, append=False),
            _source_chunk_capacity(max_command_len, temporary_path, append=True),
        )
        if cap < 1:
            raise PyvisorValidationError("command limit is too small for input files")
        started = False
        published = False
        buffered = bytearray()
        try:
            async for supplied in upload.content:
                if not isinstance(supplied, bytes):
                    raise PyvisorValidationError("input file stream yielded non-bytes")
                observed_bytes += len(supplied)
                if observed_bytes > max_bytes:
                    raise PyvisorValidationError(
                        "input file exceeds the configured byte limit"
                    )
                digest.update(supplied)
                buffered.extend(supplied)
                while len(buffered) >= cap:
                    chunk = bytes(buffered[:cap])
                    del buffered[:cap]
                    command = _source_write_command(
                        temporary_path, chunk, append=started
                    )
                    _require_upload_job(
                        await self._run_uncoordinated(session_id, command, 30)
                    )
                    started = True
            if buffered or not started:
                _require_upload_job(
                    await self._run_uncoordinated(
                        session_id,
                        _source_write_command(
                            temporary_path, bytes(buffered), append=started
                        ),
                        30,
                    )
                )
                started = True
            metadata = InputFileMetadata(
                path=path,
                row_count=upload.row_count,
                byte_count=observed_bytes,
                sha256=digest.hexdigest(),
            )
            command = (
                f"actual=$(sha256sum -- {shlex.quote(temporary_path)} | awk '{{print $1}}'); "
                f'test "$actual" = {shlex.quote(metadata.sha256)} && '
                f"mv -- {shlex.quote(temporary_path)} {shlex.quote(path)}"
            )
            if len(command) > max_command_len:
                raise PyvisorValidationError(
                    "input verification exceeds the command limit"
                )
            _require_upload_job(await self._run_uncoordinated(session_id, command, 30))
            published = True
            return metadata
        finally:
            if not published:
                with contextlib.suppress(PyvisorError):
                    await self._run_uncoordinated(
                        session_id,
                        f"rm -f -- {shlex.quote(temporary_path)}",
                        30,
                    )


def _source_write_command(path: str, content: bytes, *, append: bool) -> str:
    """Build a backend-owned, bounded binary write command for one source chunk."""
    encoded = base64.b64encode(content).decode("ascii")
    redirect = ">>" if append else ">"
    quoted_path = shlex.quote(path)
    return (
        f'umask 077; path={quoted_path}; parent=$(dirname -- "$path"); '
        f"mkdir -p -- \"$parent\" && printf '%s' '{encoded}' | base64 -d "
        f'{redirect} "$path"'
    )


def _source_chunk_capacity(max_command_len: int, path: str, *, append: bool) -> int:
    """Return the largest byte chunk whose generated source-write command fits."""
    lo, hi = 0, max_command_len
    while lo < hi:
        candidate = (lo + hi + 1) // 2
        if (
            len(_source_write_command(path, b"x" * candidate, append=append))
            <= max_command_len
        ):
            lo = candidate
        else:
            hi = candidate - 1
    return lo


def _require_upload_job(result: ComputeResult) -> None:
    """Map a failed backend-owned upload job to one transport error."""
    if result.status != "completed" or result.exit_code != 0:
        raise PyvisorUnavailableError("input file upload command failed")
