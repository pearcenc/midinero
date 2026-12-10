"""Keep midinero's owned Codex sign-in fresh (#0356).

The server refreshes only the home under midinero's application directory. The
external Codex home remains under its owner's control.

It does so with the pinned CLI rather than its own OAuth client. The CLI's
``codex debug models`` refreshes ``auth.json`` without a model call, and
only when the access token is within five minutes of its ``exp``. ``codex login
status`` never refreshes. Two properties of the CLI shape the rest of this
module:

* it rewrites ``auth.json`` in place (truncate, then write), so it runs against
  a **staging copy** and the result is validated and ``os.replace``-d into the
  home: a reader never sees half a file;
* it rotates the refresh token, so a second concurrent refresh would reuse a
  spent token and end the sign-in. An exclusive file lock on the home serialises
  refreshers across processes, and the expiry is re-read under the lock.

A refresh that fails, transiently or for good (an invalid grant exits 0 and
leaves the file untouched), shows as an unchanged expiry. It is retried until
the token expires, after which the profile resolves to "expired" and status
says to sign in again.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import importlib
import json
import logging
import os
import shutil
import tempfile
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from app import (
    appdir,
    codex_login,
    codex_profile,
    console,
    model_sources,
    runtime_settings,
)

log = logging.getLogger(__name__)

#: How long before ``exp`` a refresh is attempted. The CLI only refreshes inside
#: its own five-minute window, so this sits inside it with a minute's margin.
REFRESH_LEAD: Final = dt.timedelta(minutes=4)
#: The longest the loop sleeps, so a new sign-in is noticed without a restart.
MAX_SLEEP: Final = dt.timedelta(minutes=10)
#: Between attempts after a failed refresh, while the token is still valid.
RETRY_AFTER: Final = dt.timedelta(seconds=30)
#: How long one ``codex debug models`` may take.
CLI_TIMEOUT_SECONDS: Final = 60.0

_LOCK_FILE: Final = ".refresh.lock"

Outcome = Literal["refreshed", "not_due", "failed", "busy", "signed_out"]


@dataclass(frozen=True, slots=True)
class Attempt:
    """One refresh attempt's result. ``reason`` never carries a token."""

    outcome: Outcome
    expires_at: dt.datetime | None = None
    reason: str | None = None


def refresh_due(expires_at: dt.datetime | None, now: dt.datetime) -> bool:
    """Whether the access token is close enough to ``exp`` for the CLI to refresh."""
    return expires_at is not None and expires_at - now <= REFRESH_LEAD


def seconds_until_next(
    expires_at: dt.datetime | None, now: dt.datetime, *, failed: bool
) -> float:
    """How long the loop sleeps before it looks again."""
    if expires_at is None or expires_at <= now:
        return MAX_SLEEP.total_seconds()
    if failed and refresh_due(expires_at, now):
        return RETRY_AFTER.total_seconds()
    until_due = (expires_at - REFRESH_LEAD) - now
    return max(0.0, min(until_due, MAX_SLEEP).total_seconds())


def _access_expiry(auth_text: str) -> dt.datetime | None:
    """The access token's ``exp`` in an ``auth.json``, or ``None``."""
    try:
        tokens = json.loads(auth_text).get("tokens") or {}
    except ValueError, AttributeError:
        return None
    access = tokens.get("access_token") if isinstance(tokens, dict) else None
    return codex_profile.jwt_expiry(access) if isinstance(access, str) else None


Runner = Callable[[list[str], Mapping[str, str]], Awaitable[int | None]]


async def _run_cli(argv: list[str], env: Mapping[str, str]) -> int | None:
    """Run the CLI with its output discarded; ``None`` when it timed out."""
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        env=dict(env),
        **console.NO_WINDOW,
    )
    try:
        return await asyncio.wait_for(process.wait(), CLI_TIMEOUT_SECONDS)
    except (TimeoutError, asyncio.CancelledError) as exc:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        return None


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class TokenRefresher:
    """Refresh one owned Codex home's access token ahead of its expiry."""

    def __init__(
        self,
        *,
        cli: str,
        environ: Mapping[str, str] | None = None,
        clock: Callable[[], dt.datetime] = _utcnow,
        runner: Runner = _run_cli,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        self._cli = cli
        self._environ = os.environ if environ is None else environ
        self._clock = clock
        self._runner = runner
        self._sleep = sleep
        self.last: Attempt | None = None

    @property
    def home(self) -> Path:
        return appdir.application_directory(self._environ) / "codex"

    async def refresh_if_due(self) -> Attempt:
        """Refresh now if the token is inside the window; otherwise do nothing."""
        attempt = await self._attempt()
        if attempt.outcome != "not_due" and attempt != self.last:
            if attempt.outcome == "refreshed":
                log.info("codex token: refreshed")
            elif attempt.outcome == "failed":
                log.warning("codex token: refresh failed: %s", attempt.reason)
        self.last = attempt
        return attempt

    async def _attempt(self) -> Attempt:
        if (
            not runtime_settings.current().codex_home_owned
            or model_sources.current().active != "codex"
        ):
            return Attempt(outcome="signed_out")
        provider = codex_profile.load().provider
        if provider is not None and provider.auth_mode != "chatgpt":
            return Attempt(outcome="not_due")
        auth_path = self.home / "auth.json"
        if not auth_path.exists():
            return Attempt(outcome="signed_out")
        if codex_login.supervisor().progress().state == "pending":
            # A sign-in is about to replace auth.json; refreshing the old one
            # would race it.
            return Attempt(outcome="busy")
        if not refresh_due(_access_expiry(auth_path.read_text("utf-8")), self._clock()):
            return Attempt(outcome="not_due")
        with _locked(self.home) as held:
            if not held:
                return Attempt(outcome="busy")
            # Another process may have refreshed while this one waited.
            before = _access_expiry(auth_path.read_text("utf-8"))
            if not refresh_due(before, self._clock()):
                return Attempt(outcome="not_due", expires_at=before)
            return await self._refresh_staged(auth_path, before)

    async def _refresh_staged(
        self, auth_path: Path, before: dt.datetime | None
    ) -> Attempt:
        staging = Path(tempfile.mkdtemp(prefix=".refresh-", dir=self.home))
        try:
            for name in ("auth.json", "config.toml"):
                if (self.home / name).exists():
                    shutil.copy2(self.home / name, staging / name)
            env = codex_login.cli_environment(staging, self._environ)
            binary = shutil.which(self._cli, path=env["PATH"])
            if binary is None:
                return Attempt(
                    outcome="failed", reason="the Codex CLI is not installed"
                )
            returncode = await self._runner([binary, "debug", "models"], env)
            staged = staging / "auth.json"
            after = (
                _access_expiry(staged.read_text("utf-8")) if staged.exists() else None
            )
            if after is None or (before is not None and after <= before):
                reason = (
                    "the Codex CLI timed out"
                    if returncode is None
                    else "the token endpoint did not issue a new token"
                )
                return Attempt(outcome="failed", expires_at=before, reason=reason)
            if os.name != "nt":
                os.chmod(staged, 0o600)
            # Windows requires a writable handle to flush the staged file.
            with staged.open("r+b") as handle:
                os.fsync(handle.fileno())
            os.replace(staged, auth_path)
            return Attempt(outcome="refreshed", expires_at=after)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    async def run(self) -> None:
        """Refresh once at start, then ahead of every expiry, until cancelled."""
        while True:
            try:
                attempt = await self.refresh_if_due()
            except Exception:  # never let one bad read end the loop
                log.exception("codex token: refresh attempt raised")
                attempt = Attempt(outcome="failed", reason="the refresh attempt raised")
            expiry = attempt.expires_at
            if expiry is None:
                with contextlib.suppress(OSError):
                    expiry = _access_expiry(
                        (self.home / "auth.json").read_text("utf-8")
                    )
            await self._sleep(
                seconds_until_next(
                    expiry, self._clock(), failed=attempt.outcome == "failed"
                )
            )


@contextlib.contextmanager
def _locked(home: Path) -> Iterator[bool]:
    """An exclusive non-blocking file lock, on Unix and Windows."""
    fd = os.open(home / _LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"0")
        os.lseek(fd, 0, os.SEEK_SET)
        locker = importlib.import_module("msvcrt" if os.name == "nt" else "fcntl")
        try:
            if os.name == "nt":
                locker.locking(fd, locker.LK_NBLCK, 1)
            else:
                locker.flock(fd, locker.LOCK_EX | locker.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            os.lseek(fd, 0, os.SEEK_SET)
            if os.name == "nt":
                locker.locking(fd, locker.LK_UNLCK, 1)
            else:
                locker.flock(fd, locker.LOCK_UN)
    finally:
        os.close(fd)


_refresher: TokenRefresher | None = None
_task: asyncio.Task[None] | None = None


def start(owned: bool) -> asyncio.Task[None] | None:
    """Start one loop only when midinero selects its own Codex home."""
    global _task
    if not owned:
        return None
    if _task is None or _task.done():
        _task = asyncio.create_task(refresher().run())
    return _task


async def stop() -> None:
    """Cancel the loop and any CLI child before disabling owned mode."""
    global _task
    task, _task = _task, None
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def refresher() -> TokenRefresher:
    """The process-wide refresher, built on first use from the settings."""
    global _refresher
    if _refresher is None:
        from app.config import settings  # noqa: PLC0415

        _refresher = TokenRefresher(cli=settings.codex_cli)
    return _refresher


def reset() -> None:
    """Forget the refresher, so the next use builds a fresh one (tests)."""
    global _refresher, _task
    _refresher = None
    _task = None
