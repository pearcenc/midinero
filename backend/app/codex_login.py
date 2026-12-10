"""Sign midinero's private Codex home in from Settings (#0355).

The server runs the pinned CLI's device-code sign-in,
``codex login --device-auth``, itself.
:class:`LoginSupervisor` is single-flight: one sign-in at a time. It reads the
verification URL and one-time code from the CLI's stdout, hands them back
**once** to the caller that started the sign-in, and then holds the process
until it exits or the code expires.

Process hygiene, which the tests check:

* a fixed argv and no shell;
* a minimal environment (``CODEX_HOME``, ``HOME``, ``PATH``), so the CLI never
  inherits ``MIDINERO_DATABASE_URL``, the role map or anything else;
* the CLI's output is parsed for the URL and code and never logged. Only state
  changes are logged, and no state or reason carries the code.

A format this parser does not recognise fails the sign-in rather than guessing.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
import os
import re
import shutil
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal

from app import appdir, console, model_catalog, runtime_settings

log = logging.getLogger(__name__)

LoginState = Literal["signed_out", "pending", "signed_in", "failed"]

#: How long the CLI may take to print the URL and code before it is abandoned.
OUTPUT_TIMEOUT_SECONDS: Final = 30.0
#: The code's lifetime when the CLI does not say; the pinned CLI says 15.
DEFAULT_CODE_MINUTES: Final = 15
#: How long ``codex logout`` and ``codex login status`` may take.
COMMAND_TIMEOUT_SECONDS: Final = 15.0
CLI_VERSION: Final = "0.160.1"

#: SGR colour escapes: the CLI colours the URL and code when stdout is a pipe.
_ANSI: Final = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_URL: Final = re.compile(r"^\s*(https://\S+)\s*$")
_CODE: Final = re.compile(r"^\s*([A-Z0-9]{4,}-[A-Z0-9]{4,})\s*$")
_EXPIRES: Final = re.compile(r"expires in (\d+) minutes?")


class LoginBusy(Exception):
    """A sign-in is already pending; cancel it before starting another."""


class LoginUnavailable(Exception):
    """The sign-in could not be started; the message says why."""


@dataclass(frozen=True, slots=True)
class DeviceCode:
    """What the browser that started the sign-in shows. Returned once."""

    verification_url: str
    user_code: str = field(repr=False)
    expires_at: dt.datetime


@dataclass(frozen=True, slots=True)
class Progress:
    """The supervisor's own state. Never carries the URL or the code."""

    state: LoginState
    reason: str | None = None
    expires_at: dt.datetime | None = None


def parse_device_auth(lines: Iterable[str]) -> tuple[str, str, int] | None:
    """``(url, code, minutes)`` from the CLI's device-auth output, or ``None``.

    The URL and the code each sit alone on a line, possibly coloured; the
    expiry is in the prose above the code.
    """
    url = code = None
    minutes = DEFAULT_CODE_MINUTES
    for raw in lines:
        line = _ANSI.sub("", raw)
        if expiry := _EXPIRES.search(line):
            minutes = int(expiry.group(1))
        if url is None and (match := _URL.match(line)):
            url = match.group(1)
        elif url is not None and code is None and (match := _CODE.match(line)):
            code = match.group(1)
    if url is None or code is None:
        return None
    return url, code, minutes


def cli_environment(home: Path, environ: Mapping[str, str]) -> dict[str, str]:
    """The whole environment the CLI runs with, rooted in the owned home."""
    result = {
        "CODEX_HOME": str(home),
        "HOME": str(home),
        "PATH": environ.get("PATH") or os.defpath,
    }
    # Windows requires these to locate its runtime and temporary directory.
    for key in ("SystemRoot", "WINDIR", "TEMP", "TMP"):
        if key in environ:
            result[key] = environ[key]
    if os.name == "nt":
        result["USERPROFILE"] = str(home)
    return result


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class LoginSupervisor:
    """One device-code sign-in at a time, against one Codex home."""

    def __init__(
        self,
        *,
        cli: str,
        environ: Mapping[str, str] | None = None,
        output_timeout: float | None = None,
        clock: Callable[[], dt.datetime] = _utcnow,
    ) -> None:
        self._cli = cli
        self._environ = os.environ if environ is None else environ
        self._output_timeout = (
            OUTPUT_TIMEOUT_SECONDS if output_timeout is None else output_timeout
        )
        self._clock = clock
        self._starting = False
        self._process: asyncio.subprocess.Process | None = None
        self._watch: asyncio.Task[None] | None = None
        self._cancelling = False
        self._progress = Progress(state="signed_out")

    @property
    def home(self) -> Path:
        return appdir.application_directory(self._environ) / "codex"

    def progress(self) -> Progress:
        return self._progress

    def _set(self, progress: Progress) -> None:
        if progress.state != self._progress.state:
            log.info("codex sign-in: %s", progress.state.replace("_", " "))
        self._progress = progress

    def _argv(self, *args: str) -> list[str]:
        env = cli_environment(self.home, self._environ)
        binary = shutil.which(self._cli, path=env["PATH"])
        if binary is None:
            raise LoginUnavailable("the Codex CLI is not installed on this server")
        return [binary, *args]

    async def _check_version(self) -> None:
        """Refuse a different CLI output contract before issuing a device code."""
        process = await asyncio.create_subprocess_exec(
            *self._argv("--version"),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=cli_environment(self.home, self._environ),
            **console.NO_WINDOW,
        )
        try:
            output, _ = await asyncio.wait_for(
                process.communicate(), COMMAND_TIMEOUT_SECONDS
            )
        except TimeoutError as exc:
            await _kill(process)
            raise LoginUnavailable("the Codex CLI version check timed out") from exc
        if process.returncode != 0 or output.decode("utf-8", "replace").strip() != (
            f"codex-cli {CLI_VERSION}"
        ):
            raise LoginUnavailable("the Codex CLI version does not match this build")

    async def start(self, *, timeout: float | None = None) -> DeviceCode:
        """Start a sign-in and return its URL and code. Raises if one is pending.

        ``timeout`` overrides the code's lifetime, for tests.
        """
        if self._starting or self._process is not None:
            raise LoginBusy("a Codex sign-in is already pending")
        self._starting = True
        try:
            return await self._start(timeout)
        finally:
            self._starting = False

    async def _start(self, timeout: float | None) -> DeviceCode:
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.home.is_symlink():
            raise LoginUnavailable("the midinero-owned Codex home cannot be a symlink")
        if os.name != "nt":
            self.home.chmod(0o700)
        await self._check_version()
        argv = self._argv("login", "--device-auth")
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=cli_environment(self.home, self._environ),
            **console.NO_WINDOW,
        )
        parsed = await self._read_code(process)
        if parsed is None:
            await _kill(process)
            reason = "the Codex CLI did not print a sign-in code this server recognises"
            self._set(Progress(state="failed", reason=reason))
            raise LoginUnavailable(reason)
        url, code, minutes = parsed
        lifetime = float(minutes * 60) if timeout is None else timeout
        expires_at = self._clock() + dt.timedelta(seconds=lifetime)
        self._process = process
        self._cancelling = False
        self._set(Progress(state="pending", expires_at=expires_at))
        self._watch = asyncio.create_task(self._supervise(process, lifetime))
        return DeviceCode(verification_url=url, user_code=code, expires_at=expires_at)

    async def _read_code(
        self, process: asyncio.subprocess.Process
    ) -> tuple[str, str, int] | None:
        """Read stdout until the URL and code are both seen, EOF, or the timeout."""
        assert process.stdout is not None
        lines: list[str] = []

        async def _collect() -> tuple[str, str, int] | None:
            assert process.stdout is not None
            while raw := await process.stdout.readline():
                lines.append(raw.decode("utf-8", "replace"))
                if (parsed := parse_device_auth(lines)) is not None:
                    return parsed
            return None

        try:
            return await asyncio.wait_for(_collect(), self._output_timeout)
        except TimeoutError:
            return None

    async def _supervise(
        self, process: asyncio.subprocess.Process, lifetime: float
    ) -> None:
        """Wait for the CLI to finish; the code's lifetime is the deadline."""
        try:
            returncode = await asyncio.wait_for(_drain_and_wait(process), lifetime)
        except TimeoutError:
            await _kill(process)
            returncode = None
        finally:
            self._process = None
        if self._cancelling:
            self._set(Progress(state="signed_out"))
        elif returncode is None:
            self._set(
                Progress(
                    state="failed",
                    reason="the sign-in code expired before it was approved",
                )
            )
        elif returncode == 0:
            # The catalog is keyed on the provider, so a new account's list is
            # fetched rather than the previous sign-in's (#0261).
            model_catalog.clear_cache()
            self._set(Progress(state="signed_in"))
        else:
            self._set(
                Progress(
                    state="failed",
                    reason=f"the Codex CLI ended the sign-in without signing in "
                    f"(exit {returncode})",
                )
            )
        from app import codex_refresh, model_sources  # noqa: PLC0415

        if (
            runtime_settings.current().codex_home_owned
            and model_sources.current().active == "codex"
        ):
            codex_refresh.start(True)

    async def cancel(self) -> Literal["cancelled", "signed_out"]:
        """Cancel a pending sign-in, or else sign the Codex home out."""
        process, watch = self._process, self._watch
        if process is not None and watch is not None:
            self._cancelling = True
            await _kill(process)
            with contextlib.suppress(asyncio.CancelledError):
                await watch
            return "cancelled"
        if self._progress.state == "pending" and watch is not None:
            await watch
            return "cancelled"
        returncode = await self._run("logout")
        if returncode != 0:
            raise LoginUnavailable("Codex sign-out did not complete")
        model_catalog.clear_cache()
        self._set(Progress(state="signed_out"))
        return "signed_out"

    async def cli_signed_in(self) -> bool | None:
        """``codex login status``'s answer by exit code; ``None`` if it can't say."""
        try:
            returncode = await self._run("login", "status")
        except LoginUnavailable:
            return None
        return None if returncode is None else returncode == 0

    async def _run(self, *args: str) -> int | None:
        """Run one short CLI command with its output discarded; ``None`` = timed out."""
        process = await asyncio.create_subprocess_exec(
            *self._argv(*args),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env=cli_environment(self.home, self._environ),
            **console.NO_WINDOW,
        )
        try:
            return await asyncio.wait_for(process.wait(), COMMAND_TIMEOUT_SECONDS)
        except TimeoutError:
            await _kill(process)
            return None

    async def shutdown(self) -> None:
        """Stop a pending sign-in when the app stops; it cannot outlive the server."""
        if self._process is not None:
            await self.cancel()


async def _drain_and_wait(process: asyncio.subprocess.Process) -> int:
    """Discard the rest of stdout, so a full pipe can't stall the CLI, then wait."""
    if process.stdout is not None:
        while await process.stdout.read(4096):
            pass
    return await process.wait()


async def _kill(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
    await process.wait()


_supervisor: LoginSupervisor | None = None


def supervisor() -> LoginSupervisor:
    """The process-wide supervisor, built on first use from the settings."""
    global _supervisor
    if _supervisor is None:
        from app.config import settings  # noqa: PLC0415

        _supervisor = LoginSupervisor(cli=settings.codex_cli)
    return _supervisor


def reset() -> None:
    """Forget the supervisor, so the next use builds a fresh one (tests)."""
    global _supervisor
    _supervisor = None
