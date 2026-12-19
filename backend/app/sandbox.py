"""The agent's sandbox: which backend, and one interface over both (#0398, #0399).

**Which backend.** The sandbox is always on (#0419): the ``sandbox_backend``
settings row chooses ``pyodide`` (the default) or ``pyvisor``. Availability is
computed, never stored: Pyvisor when ``pyvisor_base_url`` is set, Pyodide when a
local host (:mod:`app.sandbox_hosts`) is installed. A turn uses Pyvisor only
when it is chosen and configured, and Pyodide otherwise
(:func:`effective_backend`). A missing Pyodide host is a configuration error
the System tab reports; the tools stay registered and a run says the sandbox is
unavailable.

**One interface.** The sandbox tools in :mod:`app.agent_tools` talk to a
:class:`Sandbox`, never to a client:

* :class:`PyvisorSandbox` wraps :class:`app.pyvisor_client.PyvisorClient` and
  builds exactly the shell commands the tools always sent.
* :class:`LocalSandbox` keeps each chat's files in a folder the backend owns
  and hands code to a compute host. ``list_dir``, ``read_file``, ``write_file``
  and published inputs never leave the backend; ``run_python`` sends the
  workspace and the code, and copies the changed files back — except under
  ``inputs/`` and ``uploads/``, which only the application writes.

**Uploads.** Files the user attaches to a chat (#0413) are written to
``uploads/`` in the same backend-owned folder, whichever backend is chosen:
that copy is the original, read by ``view_image`` and the Import action. Only
Pyodide sees it as ``/workspace/uploads``; Pyvisor's container never receives
it (#0420).

**Folders.** ``<database stem>-sandbox/<chat uid>/`` beside the database file,
so a checkout's sits beside ``midinero.db``, the desktop app's in its
application directory, and an evaluation's beside its disposable ``*.test.db``
— never in the application directory (docs/database.md). A folder is created
on first use, kept with its chat, and deleted with it.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import shlex
import shutil
import uuid
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal, Protocol

from app.chat_uploads import UPLOAD_DIRECTORY, UPLOADS
from app.config import Settings
from app.pyvisor_client import (
    DEFAULT_COMMAND_LIMIT,
    DEFAULT_MAX_FILE_BYTES,
    InputFileUpload,
    PyvisorClient,
    build_write_command,
    validate_compute,
    write_file_max_content_len,
)
from app.sandbox_contract import (
    ComputeResult,
    SandboxBusyError,
    SandboxUnavailableError,
    SandboxValidationError,
    completed,
    failed,
)
from app.sandbox_hosts import ComputeHost, current_host, host_status
from app.sandbox_inputs import INPUT_DIRECTORY, InputFileMetadata, validate_input_path

SandboxBackend = Literal["pyodide", "pyvisor"]
BACKENDS: tuple[SandboxBackend, ...] = ("pyodide", "pyvisor")
WORKSPACE = "/workspace"
INPUTS = "inputs"
SANDBOX_IMAGE_MANIFEST_PATH = "/etc/pyvisor-sandbox-image.json"
#: A run's combined stdout and stderr, kept as head and tail by the harness.
LOCAL_OUTPUT_CAP = 200_000


# ---- which backend -----------------------------------------------------------


@dataclass(frozen=True)
class BackendAvailability:
    backend: SandboxBackend
    available: bool
    reason: str | None
    host: str | None = None


def availability(settings: Settings) -> dict[SandboxBackend, BackendAvailability]:
    """Each backend's availability, computed from what is configured now."""
    local = host_status(settings)
    return {
        "pyodide": BackendAvailability(
            "pyodide", local.available, local.reason, local.kind
        ),
        "pyvisor": BackendAvailability(
            "pyvisor",
            bool(getattr(settings, "pyvisor_base_url", "")),
            None
            if getattr(settings, "pyvisor_base_url", "")
            else "No Pyvisor server is configured (MIDINERO_PYVISOR_BASE_URL).",
        ),
    }


def effective_backend(stored: str, settings: Settings) -> SandboxBackend:
    """Pyvisor when it is chosen and configured, otherwise Pyodide (#0419)."""
    if stored == "pyvisor" and availability(settings)["pyvisor"].available:
        return "pyvisor"
    return "pyodide"


# ---- folders -----------------------------------------------------------------


def workspace_root(settings: Settings) -> Path | None:
    """The directory holding every chat's local sandbox folder, or ``None``."""
    from app.sql_query import database_path

    database = database_path(settings)
    if database is None:
        return None
    return database.parent / f"{database.name.removesuffix('.db')}-sandbox"


def session_folder(
    settings: Settings, chat_uid: uuid.UUID | str, *, mcp: bool = False
) -> Path | None:
    root = workspace_root(settings)
    if root is None:
        return None
    key = chat_uid.hex if isinstance(chat_uid, uuid.UUID) else uuid.UUID(chat_uid).hex
    return root / (f"mcp-{key}" if mcp else key)


def delete_session_folder(
    settings: Settings, chat_uid: uuid.UUID | str, *, mcp: bool = False
) -> None:
    """Remove one chat's folder (deleting the chat deletes its sandbox)."""
    folder = session_folder(settings, chat_uid, mcp=mcp)
    if folder is not None and folder.is_dir():
        shutil.rmtree(folder, ignore_errors=True)


def delete_all_session_folders(settings: Settings) -> None:
    root = workspace_root(settings)
    if root is not None and root.is_dir():
        shutil.rmtree(root, ignore_errors=True)


class UploadTooLargeError(ValueError):
    """An upload over the per-file cap or the chat's workspace cap (#0413)."""


# ---- the interface -------------------------------------------------------------


class Sandbox(Protocol):
    """What the sandbox tools need from any backend.

    ``preflight_*`` returns a validation message before anything runs; the
    operations return a terminal :class:`ComputeResult` or raise a
    :class:`app.sandbox_contract.SandboxError`.
    """

    backend: SandboxBackend

    def preflight_list_dir(self, path: str) -> str | None: ...

    async def list_dir(self, path: str, timeout: int) -> ComputeResult: ...

    def preflight_read(
        self, path: str, start_line: int, line_limit: int | None
    ) -> str | None: ...

    async def read_text(
        self, path: str, start_line: int, line_limit: int | None, timeout: int
    ) -> ComputeResult: ...

    def preflight_write(self, path: str, content: str, append: bool) -> str | None: ...

    async def write_text(
        self, path: str, content: str, append: bool, timeout: int
    ) -> ComputeResult: ...

    async def describe(self, timeout: int) -> ComputeResult: ...

    async def publish_input(self, upload: InputFileUpload) -> InputFileMetadata: ...


class PyvisorSandbox:
    """Pyvisor through its job API: every operation is a short shell command."""

    backend: SandboxBackend = "pyvisor"

    def __init__(self, client: Any, session_id: str, settings: Any) -> None:
        self.client = client
        self.session_id = session_id
        self.settings = settings
        self.max_command_len: int = getattr(
            settings, "pyvisor_max_command_len", DEFAULT_COMMAND_LIMIT
        )
        self.max_file_bytes: int = getattr(
            settings, "pyvisor_max_file_bytes", DEFAULT_MAX_FILE_BYTES
        )

    def _validate(self, command: str) -> str | None:
        return validate_compute(command, None, max_command_len=self.max_command_len)

    @staticmethod
    def list_command(path: str) -> str:
        return f"ls -la -- {shlex.quote(path)}"

    @staticmethod
    def read_command(path: str, start_line: int, line_limit: int | None) -> str:
        if line_limit is None:
            return f"cat -- {shlex.quote(path)}"
        return (
            f"sed -n '{start_line},{start_line + line_limit - 1}p' "
            f"-- {shlex.quote(path)}"
        )

    def preflight_list_dir(self, path: str) -> str | None:
        return self._validate(self.list_command(path))

    async def list_dir(self, path: str, timeout: int) -> ComputeResult:
        return await self.run_shell(self.list_command(path), timeout)

    def preflight_read(
        self, path: str, start_line: int, line_limit: int | None
    ) -> str | None:
        return self._validate(self.read_command(path, start_line, line_limit))

    async def read_text(
        self, path: str, start_line: int, line_limit: int | None, timeout: int
    ) -> ComputeResult:
        return await self.run_shell(
            self.read_command(path, start_line, line_limit), timeout
        )

    def preflight_write(self, path: str, content: str, append: bool) -> str | None:
        content_bytes = len(content.encode("utf-8"))
        if content_bytes > self.max_file_bytes:
            return (
                f"content is too large ({content_bytes} bytes; max "
                f"{self.max_file_bytes} for one file)"
            )
        write_cap = write_file_max_content_len(
            self.max_command_len,
            path,
            append=append,
            max_file_bytes=self.max_file_bytes,
        )
        if len(content) > write_cap:
            return (
                f"content is too large ({len(content)} chars; max {write_cap} "
                f"for this path under the {self.max_command_len}-char command bound)"
            )
        # base64 expands UTF-8 bytes, so a char cap alone could let multi-byte
        # content exceed the command bound.
        command = build_write_command(
            path, content, append=append, max_file_bytes=self.max_file_bytes
        )
        if len(command) > self.max_command_len:
            return (
                "content is too large for this path after base64/UTF-8 encoding "
                f"(command is {len(command)} chars; max {self.max_command_len})"
            )
        return None

    async def write_text(
        self, path: str, content: str, append: bool, timeout: int
    ) -> ComputeResult:
        command = build_write_command(
            path, content, append=append, max_file_bytes=self.max_file_bytes
        )
        return await self.run_shell(command, timeout)

    async def describe(self, timeout: int) -> ComputeResult:
        return await self.run_shell(f"cat -- {SANDBOX_IMAGE_MANIFEST_PATH}", timeout)

    async def run_shell(self, command: str, timeout: int) -> ComputeResult:
        result: ComputeResult = await self.client.run(self.session_id, command, timeout)
        return result

    async def publish_input(self, upload: InputFileUpload) -> InputFileMetadata:
        metadata: InputFileMetadata = await self.client.upload_input_file(
            self.session_id,
            upload,
            max_bytes=self.max_file_bytes,
            max_command_len=self.max_command_len,
        )
        return metadata


def pyvisor_sandbox(settings: Settings, chat_uid: uuid.UUID | str) -> PyvisorSandbox:
    from app.pyvisor_client import compute_session_id

    client = PyvisorClient(
        settings.pyvisor_base_url, poll_deadline=settings.pyvisor_poll_timeout_seconds
    )
    return PyvisorSandbox(client, compute_session_id(chat_uid), settings)


# One job at a time per folder, process-wide: overlapping requests build
# distinct sandbox objects for the same chat.
_FOLDER_LOCKS: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


class LocalSandbox:
    """A chat's folder on this machine, computed on by a local host (#0399)."""

    backend: SandboxBackend = "pyodide"

    def __init__(
        self,
        folder: Path,
        host: ComputeHost | None,
        *,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
        max_workspace_bytes: int = 50_000_000,
        limits: dict[str, Any] | None = None,
    ) -> None:
        self.folder = folder
        self.host = host
        self.max_file_bytes = max_file_bytes
        self.max_workspace_bytes = max_workspace_bytes
        self.limits = limits or {}
        self._lock = _FOLDER_LOCKS[str(folder)]

    # ---- paths ---------------------------------------------------------------

    def relative(self, path: str) -> str:
        """The workspace-relative form of an agent path, or raise ``ValueError``.

        ``/workspace/x`` and ``x`` name the same file. Anything that leaves the
        workspace — ``..``, another absolute path, or a symlink — is refused.
        """
        text = str(path).strip()
        if "\x00" in text:
            raise ValueError("path contains a NUL byte")
        if text in ("", ".", WORKSPACE, f"{WORKSPACE}/"):
            return ""
        if text.startswith(f"{WORKSPACE}/"):
            text = text[len(WORKSPACE) + 1 :]
        elif text.startswith("/"):
            raise ValueError(f"{path} is outside {WORKSPACE}")
        parts = [part for part in PurePosixPath(text).parts if part not in ("", ".")]
        if any(part == ".." for part in parts):
            raise ValueError(f"{path} leaves {WORKSPACE}")
        relative = "/".join(parts)
        current = self.folder
        for part in parts:
            current = current / part
            if current.is_symlink():
                raise ValueError(f"{path} goes through a symbolic link")
        return relative

    def _host_path(self, relative: str) -> Path:
        return self.folder / relative if relative else self.folder

    @staticmethod
    def _is_input(relative: str) -> bool:
        return relative == INPUTS or relative.startswith(f"{INPUTS}/")

    @staticmethod
    def _is_upload(relative: str) -> bool:
        return relative == UPLOADS or relative.startswith(f"{UPLOADS}/")

    def _is_protected(self, relative: str) -> bool:
        """Folders only the application writes: published inputs and uploads."""
        return self._is_input(relative) or self._is_upload(relative)

    def _ensure(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _files(self) -> dict[str, Path]:
        found: dict[str, Path] = {}
        if not self.folder.is_dir():
            return found
        for root, dirs, files in os.walk(self.folder, followlinks=False):
            dirs[:] = [d for d in dirs if not (Path(root) / d).is_symlink()]
            for name in files:
                path = Path(root) / name
                if path.is_symlink() or not path.is_file():
                    continue
                found[path.relative_to(self.folder).as_posix()] = path
        return found

    def _workspace_bytes(self) -> int:
        return sum(path.stat().st_size for path in self._files().values())

    # ---- files ---------------------------------------------------------------

    def preflight_list_dir(self, path: str) -> str | None:
        try:
            self.relative(path)
        except ValueError as exc:
            return str(exc)
        return None

    async def list_dir(self, path: str, timeout: int) -> ComputeResult:
        self._ensure()
        relative = self.relative(path)
        target = self._host_path(relative)
        shown = f"{WORKSPACE}/{relative}".rstrip("/") or WORKSPACE
        if not target.exists():
            return failed(f"list_dir: {shown}: no such directory\n", exit_code=2)
        if not target.is_dir():
            return failed(f"list_dir: {shown}: not a directory\n", exit_code=2)
        lines = [f"{shown}:"]
        for entry in sorted(target.iterdir(), key=lambda p: p.name):
            if entry.is_symlink():
                continue
            if entry.is_dir():
                lines.append(f"dir   {'-':>12}  {entry.name}/")
            else:
                lines.append(f"file  {entry.stat().st_size:>12}  {entry.name}")
        return completed("\n".join(lines) + "\n")

    def preflight_read(
        self, path: str, start_line: int, line_limit: int | None
    ) -> str | None:
        return self.preflight_list_dir(path)

    async def read_text(
        self, path: str, start_line: int, line_limit: int | None, timeout: int
    ) -> ComputeResult:
        relative = self.relative(path)
        target = self._host_path(relative)
        shown = f"{WORKSPACE}/{relative}"
        if not target.is_file():
            return failed(f"read_file: {shown}: no such file\n")
        text = target.read_bytes().decode("utf-8", errors="replace")
        if line_limit is None:
            return completed(text)
        lines = text.splitlines(keepends=True)
        return completed("".join(lines[start_line - 1 : start_line - 1 + line_limit]))

    def preflight_write(self, path: str, content: str, append: bool) -> str | None:
        try:
            relative = self.relative(path)
        except ValueError as exc:
            return str(exc)
        if not relative:
            return f"{path} is a directory"
        if self._is_input(relative):
            return (
                f"{INPUT_DIRECTORY} is written only by the application; write "
                f"your file elsewhere in {WORKSPACE}"
            )
        if self._is_upload(relative):
            return (
                f"{UPLOAD_DIRECTORY} holds the user's uploaded files and is "
                f"read-only; write your file elsewhere in {WORKSPACE}"
            )
        size = len(content.encode("utf-8"))
        if size > self.max_file_bytes:
            return f"content is too large ({size} bytes; max {self.max_file_bytes} for one file)"
        return None

    async def write_text(
        self, path: str, content: str, append: bool, timeout: int
    ) -> ComputeResult:
        self._ensure()
        relative = self.relative(path)
        target = self._host_path(relative)
        if target.is_dir():
            return failed(f"write_file: {WORKSPACE}/{relative}: is a directory\n")
        data = content.encode("utf-8")
        existing = target.stat().st_size if append and target.is_file() else 0
        if existing + len(data) > self.max_file_bytes:
            return failed(
                f"write_file: the file would exceed {self.max_file_bytes} bytes\n"
            )
        others = self._workspace_bytes() - (
            target.stat().st_size if target.is_file() else 0
        )
        if others + existing + len(data) > self.max_workspace_bytes:
            return failed(
                f"write_file: the workspace would exceed {self.max_workspace_bytes} "
                "bytes; remove files you no longer need\n"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("ab" if append else "wb") as handle:
            handle.write(data)
        return completed("")

    # ---- inputs --------------------------------------------------------------

    async def publish_input(self, upload: InputFileUpload) -> InputFileMetadata:
        """Write backend-owned rows straight to ``inputs/`` (no upload needed)."""
        path = f"{INPUT_DIRECTORY}/{upload.filename}"
        validate_input_path(path)
        if upload.row_count < 0:
            raise SandboxValidationError("invalid input-file row count")
        self._ensure()
        inputs = self.folder / INPUTS
        inputs.mkdir(exist_ok=True)
        final = inputs / upload.filename
        temporary = inputs / f".{upload.filename}.tmp"
        digest = hashlib.sha256()
        observed = 0
        async with self._lock:
            try:
                with temporary.open("wb") as handle:
                    async for chunk in upload.content:
                        if not isinstance(chunk, bytes):
                            raise SandboxValidationError(
                                "input file stream yielded non-bytes"
                            )
                        observed += len(chunk)
                        if observed > self.max_file_bytes:
                            raise SandboxValidationError(
                                "input file exceeds the configured byte limit"
                            )
                        digest.update(chunk)
                        handle.write(chunk)
                temporary.replace(final)
            finally:
                temporary.unlink(missing_ok=True)
            self._prune_inputs(keep=final)
        return InputFileMetadata(
            path=path,
            row_count=upload.row_count,
            byte_count=observed,
            sha256=digest.hexdigest(),
        )

    def _prune_inputs(self, *, keep: Path | None = None, extra: int = 0) -> None:
        """Drop the oldest published inputs while the workspace is over its cap.

        ``extra`` is bytes about to be added. An input is re-created by calling
        its data tool again; a file the agent wrote, and an upload, is never
        pruned.
        """
        directory = self.folder / INPUTS
        if not directory.is_dir():
            return
        inputs = sorted(
            (p for p in directory.iterdir() if p.is_file() and p != keep),
            key=lambda p: p.stat().st_mtime,
        )
        total = self._workspace_bytes() + extra
        for path in inputs:
            if total <= self.max_workspace_bytes:
                break
            total -= path.stat().st_size
            path.unlink(missing_ok=True)

    # ---- uploads (#0413) -------------------------------------------------------

    def upload_file(self, name: str) -> Path:
        """The backend's copy of an upload, the original every reader uses."""
        return self.folder / UPLOADS / name

    async def store_upload(
        self, name: str, data: bytes, *, max_file_bytes: int
    ) -> None:
        """Write an upload's bytes as-is, atomically, under ``uploads/``.

        Raises :class:`UploadTooLargeError` when the file is over
        ``max_file_bytes`` or the workspace cannot hold it after pruning
        published inputs; uploads are never pruned to make room.
        """
        if len(data) > max_file_bytes:
            raise UploadTooLargeError(
                f"{name} is {len(data):,} bytes; one upload may be at most "
                f"{max_file_bytes:,} bytes"
            )
        async with self._lock:
            self._ensure()
            self._prune_inputs(extra=len(data))
            total = self._workspace_bytes() + len(data)
            if total > self.max_workspace_bytes:
                raise UploadTooLargeError(
                    f"{name} does not fit: this chat's workspace may hold at most "
                    f"{self.max_workspace_bytes:,} bytes; remove an upload or start "
                    "a new chat"
                )
            directory = self.folder / UPLOADS
            directory.mkdir(exist_ok=True)
            temporary = directory / f".{name}.tmp"
            try:
                temporary.write_bytes(data)
                temporary.replace(directory / name)
            finally:
                temporary.unlink(missing_ok=True)

    async def remove_upload(self, name: str) -> None:
        async with self._lock:
            self.upload_file(name).unlink(missing_ok=True)

    # ---- running code ----------------------------------------------------------

    async def describe(self, timeout: int) -> ComputeResult:
        if self.host is None:
            raise SandboxUnavailableError("no local sandbox host is available")
        info = await self.host.info()
        return completed(json.dumps(info, sort_keys=True))

    def preflight_run(self, script: str | None) -> str | None:
        if script is None:
            return None
        try:
            relative = self.relative(script)
        except ValueError as exc:
            return str(exc)
        if not relative:
            return "path must name a Python file in the workspace"
        return None

    async def run_python(
        self,
        *,
        code: str | None,
        script: str | None,
        args: list[str],
        timeout: int,
    ) -> ComputeResult:
        if self.host is None:
            raise SandboxUnavailableError("no local sandbox host is available")
        if self._lock.locked():
            raise SandboxBusyError(
                "this chat's sandbox is still finishing a previous job"
            )
        async with self._lock:
            self._ensure()
            relative_script = self.relative(script) if script is not None else None
            if (
                relative_script is not None
                and not self._host_path(relative_script).is_file()
            ):
                return failed(
                    f"run_python: {WORKSPACE}/{relative_script}: no such file\n",
                    exit_code=2,
                )
            files = self._files()
            total = sum(path.stat().st_size for path in files.values())
            if total > self.max_workspace_bytes:
                return failed(
                    f"the workspace holds {total} bytes, over its "
                    f"{self.max_workspace_bytes}-byte limit; remove files you no "
                    "longer need\n"
                )
            job = {
                "files": {
                    name: base64.b64encode(path.read_bytes()).decode("ascii")
                    for name, path in files.items()
                },
                "code": code,
                "script": relative_script,
                "args": args,
                "timeout_ms": timeout * 1000,
                "output_cap": LOCAL_OUTPUT_CAP,
            }
            result = await self.host.run(self.folder.name, job)
            notes, changed_paths = self._apply(result, set(files))
            stderr = str(result.get("stderr", ""))
            if notes:
                stderr = (stderr + "\n" if stderr else "") + "\n".join(notes) + "\n"
            exit_code = result.get("exit_code")
            return ComputeResult(
                status=str(result.get("status") or "runtime_error"),
                exit_code=exit_code if isinstance(exit_code, int) else None,
                stdout=str(result.get("stdout", "")),
                stderr=stderr,
                truncated=bool(result.get("truncated")),
                job_id=f"local-{uuid.uuid4().hex[:12]}",
                changed_paths=tuple(changed_paths),
            )

    def _apply(
        self, result: dict[str, Any], before: set[str]
    ) -> tuple[list[str], list[str]]:
        """Copy a job's changes back, refusing ``inputs/`` and ``uploads/``."""
        notes: list[str] = []
        changed: dict[str, bytes] = {}
        discarded = False
        discarded_uploads = False
        for name, encoded in dict(result.get("changed") or {}).items():
            try:
                relative = self.relative(name)
            except ValueError:
                notes.append(f"note: {name} is outside {WORKSPACE} and was discarded")
                continue
            if self._is_upload(relative):
                discarded_uploads = True
                continue
            if not relative or self._is_input(relative):
                discarded = True
                continue
            changed[relative] = base64.b64decode(encoded)
        deleted = []
        for name in list(result.get("deleted") or []):
            with contextlib.suppress(ValueError):
                relative = self.relative(name)
                if relative and relative in before:
                    if self._is_upload(relative):
                        discarded_uploads = True
                    elif self._is_input(relative):
                        discarded = True
                    else:
                        deleted.append(relative)
        if discarded:
            notes.append(
                f"note: changes under {INPUT_DIRECTORY} were discarded; it is "
                "written only by the application"
            )
        if discarded_uploads:
            notes.append(
                f"note: changes under {UPLOAD_DIRECTORY} were discarded; the "
                "user's uploads are read-only, so write results elsewhere"
            )
        current = self._workspace_bytes()
        growth = sum(len(data) for data in changed.values()) - sum(
            self._host_path(name).stat().st_size
            for name in changed
            if self._host_path(name).is_file()
        )
        if current + growth > self.max_workspace_bytes:
            notes.append(
                f"note: the job's file changes were discarded because the "
                f"workspace would exceed {self.max_workspace_bytes} bytes"
            )
            return notes, []
        for relative, data in changed.items():
            target = self._host_path(relative)
            if target.is_dir():
                notes.append(f"note: {relative} is a directory and was not replaced")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        for relative in deleted:
            self._host_path(relative).unlink(missing_ok=True)
        return notes, sorted([*changed, *deleted])


def local_sandbox(
    settings: Settings, chat_uid: uuid.UUID | str, *, mcp: bool = False
) -> LocalSandbox | None:
    folder = session_folder(settings, chat_uid, mcp=mcp)
    if folder is None:
        return None
    return LocalSandbox(
        folder,
        current_host(settings),
        max_file_bytes=getattr(
            settings, "pyvisor_max_file_bytes", DEFAULT_MAX_FILE_BYTES
        ),
        max_workspace_bytes=getattr(
            settings, "sandbox_workspace_max_bytes", 50_000_000
        ),
    )


def build_sandbox(
    backend: SandboxBackend, settings: Settings, chat_uid: uuid.UUID | str
) -> Sandbox | None:
    """The sandbox a turn's tools use, or ``None`` with no database file."""
    if backend == "pyvisor":
        return pyvisor_sandbox(settings, chat_uid)
    return local_sandbox(settings, chat_uid)
