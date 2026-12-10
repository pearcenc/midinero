"""What every sandbox backend returns and raises (#0399).

The agent's sandbox tools speak to one interface (:mod:`app.sandbox`) whatever
runs the code: Pyvisor over HTTP, or Pyodide on this machine. This module is the
vocabulary they share: a terminal :class:`ComputeResult` and a small error
family the tools map to recovery guidance. Pyvisor's own error types subclass
these, so a tool catching ``SandboxBusyError`` catches Pyvisor's 409 too.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: The terminal job statuses every backend may return.
TERMINAL_STATUSES = frozenset({"completed", "timed_out", "cancelled", "runtime_error"})


class SandboxError(Exception):
    """Base error for any sandbox failure. ``code`` is a stable audit token."""

    code = "sandbox_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class SandboxValidationError(SandboxError):
    """The request was refused before or by the backend's own validation."""

    code = "sandbox_validation_error"


class SandboxNotFoundError(SandboxError):
    """The session, job or file does not exist."""

    code = "sandbox_not_found"


class SandboxBusyError(SandboxError):
    """The session already has a live job — one job per sandbox session."""

    code = "sandbox_busy"


class SandboxUnavailableError(SandboxError):
    """The backend could not be reached or failed."""

    code = "sandbox_unavailable"


class SandboxPollTimedOutError(SandboxError):
    """A job stayed running past the wall-clock deadline and was abandoned."""

    code = "sandbox_poll_timeout"


@dataclass(frozen=True)
class ComputeResult:
    """A terminal sandbox outcome surfaced to the model by the sandbox tools.

    ``status`` is one of :data:`TERMINAL_STATUSES` (anything else is reported as
    unrecognized). ``exit_code`` is ``None`` until a process exit is known.
    ``stdout``/``stderr`` are text; ``truncated`` reports whether either stream
    was cut by an output cap. ``changed_paths`` lists the workspace files a
    local run wrote back (empty for Pyvisor, whose files never leave it).
    """

    status: str
    exit_code: int | None
    stdout: str
    stderr: str
    truncated: bool
    job_id: str
    changed_paths: tuple[str, ...] = field(default=())

    @property
    def ok(self) -> bool:
        """True only for a ``completed`` job (regardless of exit code)."""
        return self.status == "completed"


def completed(stdout: str, *, job_id: str = "local") -> ComputeResult:
    """A successful result for a backend-side operation that ran no code."""
    return ComputeResult(
        status="completed",
        exit_code=0,
        stdout=stdout,
        stderr="",
        truncated=False,
        job_id=job_id,
    )


def failed(stderr: str, *, exit_code: int = 1, job_id: str = "local") -> ComputeResult:
    """A non-zero result for a backend-side operation that the model can fix."""
    return ComputeResult(
        status="completed",
        exit_code=exit_code,
        stdout="",
        stderr=stderr,
        truncated=False,
        job_id=job_id,
    )
