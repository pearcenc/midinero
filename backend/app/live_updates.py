"""Coalesced UI invalidation for committed SQLite and local runtime state."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Request
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from starlette.responses import StreamingResponse

from app import (
    backup,
    clock,
    codex_login,
    codex_profile,
    codex_refresh,
    model_catalog,
    model_sources,
    settings_file,
)
from app.authz import read_safe
from app.config import settings
from app.sandbox_hosts import host_status

log = logging.getLogger(__name__)
router = APIRouter()
POLL_SECONDS = 0.75
HEARTBEAT_SECONDS = 15
# Also bounds the drain of servers launched directly through the uvicorn CLI.
LEASE_SECONDS = 30
CATCH_UP_SECONDS = 0.2


def _stamp(path: Path) -> tuple[int, int, int, int, int] | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)


@dataclass(frozen=True)
class RuntimeSnapshot:
    settings: object
    backups: object
    codex: object
    credentials: object
    sandbox: object


class RuntimeFiles:
    """Sample independent sources, retaining a failing source's last good value."""

    def __init__(self, database: Path | None) -> None:
        self.database = database
        self.backup_stamp: object = None
        self.latest: str | None = None
        self.profile_stamp: object = None
        self.expiry: dt.datetime | None = None
        self.values: dict[str, object] = {}
        self.failed: set[str] = set()

    def _read(self, name: str, read: Callable[[], object]) -> object:
        try:
            self.values[name] = read()
        except Exception:
            if name not in self.failed:
                log.warning("Could not sample live %s state", name, exc_info=True)
                self.failed.add(name)
        else:
            self.failed.discard(name)
        return self.values.get(name)

    def _backups(self) -> tuple[bool, str | None]:
        root = backup.backup_root()
        folder = (
            backup.database_folder(self.database, root)
            if root is not None and self.database is not None
            else None
        )
        backup_stamp = (folder, _stamp(folder) if folder is not None else None)
        if backup_stamp != self.backup_stamp:
            self.latest = backup.latest_automatic(self.database)
            self.backup_stamp = backup_stamp
        return root is not None, self.latest

    def _codex(self) -> tuple[object, ...]:
        home = codex_profile.codex_home()
        profile_stamp = (
            home,
            *(_stamp(home / name) for name in ("config.toml", "auth.json")),
        )
        if profile_stamp != self.profile_stamp:
            resolved = codex_profile.load().provider
            self.expiry = (
                codex_profile.jwt_expiry(resolved.credential)
                if resolved is not None
                and resolved.auth_mode == "chatgpt"
                and resolved.credential is not None
                else None
            )
            self.profile_stamp = profile_stamp
        refresh = codex_refresh.refresher().last
        return (
            profile_stamp,
            _stamp(home / "models_cache.json"),
            self.expiry is not None and dt.datetime.now(dt.UTC) >= self.expiry,
            codex_login.supervisor().progress(),
            refresh.reason if refresh and refresh.outcome == "failed" else None,
        )

    def _credentials(self) -> tuple[object, ...]:
        return model_sources.current().active, model_sources.credential_files_stamp()

    def sample(self) -> RuntimeSnapshot:
        return RuntimeSnapshot(
            settings=self._read("settings", lambda: _stamp(settings_file.path())),
            backups=self._read("backup", self._backups),
            codex=self._read("Codex", self._codex),
            credentials=self._read("provider credentials", self._credentials),
            sandbox=self._read("sandbox", lambda: host_status(settings)),
        )


async def _data_version(connection: AsyncConnection) -> int:
    value = (await connection.exec_driver_sql("PRAGMA main.data_version")).scalar_one()
    await connection.rollback()
    return int(value)


class LiveUpdates:
    """One observer and a latest-value broadcast with no per-client queue."""

    def __init__(self, engine: AsyncEngine, database: Path | None) -> None:
        self.engine = engine
        self.database = database
        self.epoch = uuid4().hex
        self.data_revision = 0
        self.runtime_revision = 0
        self.changed = asyncio.Event()
        self.ready = asyncio.Event()
        self.stopped = asyncio.Event()
        self.sample_requested = asyncio.Event()
        self.next_sample = asyncio.Event()

    @property
    def revision(self) -> str:
        return f"{self.epoch}/{self.data_revision}/{self.runtime_revision}"

    def close(self) -> None:
        self.stopped.set()
        self.changed.set()
        self.sample_requested.set()
        self.next_sample.set()

    async def catch_up(self) -> None:
        """Let concurrent subscribers share a fresh baseline before their reads."""
        sample = self.next_sample
        self.sample_requested.set()
        with suppress(TimeoutError):
            await asyncio.wait_for(sample.wait(), CATCH_UP_SECONDS)

    def _publish(self, *, data: bool, runtime: bool) -> None:
        if data or runtime:
            self.data_revision += int(data)
            self.runtime_revision += int(runtime)
            self.changed.set()
            self.changed = asyncio.Event()

    async def observe(self) -> None:
        files = RuntimeFiles(self.database)
        last_runtime: RuntimeSnapshot | None = None
        last_day = clock.today()
        last_version: int | None = None
        connection: AsyncConnection | None = None
        database_stamp = _stamp(self.database) if self.database is not None else None
        identity = database_stamp[:2] if database_stamp is not None else None
        try:
            while not self.stopped.is_set():
                sample = self.next_sample
                self.next_sample = asyncio.Event()
                self.sample_requested.clear()
                data_changed = False
                runtime_changed = False
                try:
                    if self.database is not None:
                        stamp = await asyncio.to_thread(_stamp, self.database)
                        if stamp is None or stamp[:2] != identity:
                            # A live file cannot be replaced under SQLite's WAL.
                            self.close()
                            log.error(
                                "The live database file changed identity; restart required"
                            )
                            return
                        if connection is None:
                            connection = await self.engine.connect()
                            data_changed = self.ready.is_set()
                        version = await _data_version(connection)
                        data_changed |= (
                            last_version is not None and version != last_version
                        )
                        last_version = version
                except Exception:
                    if connection is not None:
                        await connection.close()
                        connection = None
                    last_version = None
                    log.warning(
                        "Could not sample the live database revision", exc_info=True
                    )

                runtime = await asyncio.to_thread(files.sample)
                if last_runtime is not None:
                    runtime_changed = runtime != last_runtime
                    if (
                        runtime.codex != last_runtime.codex
                        or runtime.credentials != last_runtime.credentials
                    ):
                        model_catalog.clear_cache()
                last_runtime = runtime
                day = clock.today()
                self._publish(
                    data=data_changed or day != last_day, runtime=runtime_changed
                )
                last_day = day
                self.ready.set()
                sample.set()
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.sample_requested.wait(), POLL_SECONDS)
        finally:
            self.ready.set()
            self.close()
            if connection is not None:
                with suppress(Exception):
                    await connection.close()

    async def frames(self, *, require_token: bool) -> AsyncIterator[str]:
        sent = None
        deadline = asyncio.get_running_loop().time() + LEASE_SECONDS
        while not self.stopped.is_set():
            if require_token:
                try:
                    if settings_file.values()["desktop_token_required"]:
                        return
                except settings_file.SettingsFileError:
                    return
            revision = self.revision
            changed = self.changed
            if revision != sent:
                sent = revision
                yield f"id: {revision}\ndata: {revision}\n\n"
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return
            try:
                await asyncio.wait_for(
                    changed.wait(), min(HEARTBEAT_SECONDS, remaining)
                )
            except TimeoutError:
                yield ": keepalive\n\n"


@router.get("/api/live-updates")
@read_safe
async def stream_updates(request: Request) -> StreamingResponse:
    """Subscribe using the same request authentication as other UI reads."""
    updates: LiveUpdates = request.app.state.live_updates
    require_token = getattr(request.state, "desktop_without_token", False)
    await updates.catch_up()
    return StreamingResponse(
        updates.frames(require_token=require_token),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
