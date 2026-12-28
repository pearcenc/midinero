"""Run the app on the bind it is configured for (story #0307).

``python -m app.serve`` is the one place that turns configuration into a
listening socket, so ``MIDINERO_HOST``/``MIDINERO_PORT`` cannot disagree with
what :mod:`app.bind` validated. A ``uvicorn --host`` typed by hand can; that is
why the container entrypoint uses this module rather than passing its own flags.
``--desktop-port`` reads the stored localhost port for the Electron launcher
from the app-wide settings file; it does not open a listener (#0389, #0425).
"""

from __future__ import annotations

import logging
import os
import socket
import sys
from threading import Thread

import uvicorn
from fastapi import FastAPI

from app.config import settings

log = logging.getLogger("uvicorn.error")
# Leave time for lifespan cleanup before the Windows shell's hard stop.
DESKTOP_REQUEST_DRAIN_SECONDS = 5


def desktop_port() -> int:
    """The desktop's stored port, from the settings file, before anything serves.

    The port is app-wide (#0425), so this reads no database; it creates the
    settings file with defaults if it is missing.
    """
    from app import settings_file  # noqa: PLC0415

    settings_file.ensure()
    return int(settings_file.values()["desktop_port"])


class AppServer(uvicorn.Server):
    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        # Uvicorn drains responses before lifespan shutdown. End the revision
        # feed here so a desktop database switch can release its SQLite lock.
        application = self.config.app
        if isinstance(application, FastAPI):
            updates = getattr(application.state, "live_updates", None)
            if updates is not None:
                updates.close()
        await super().shutdown(sockets)


def main() -> None:
    """Serve the application on the configured host and port."""
    if sys.argv[1:] == ["--desktop-port"]:
        print(desktop_port())
        return
    from app.main import app  # noqa: PLC0415

    stop_on_desktop_eof = os.environ.get("MIDINERO_DESKTOP_STOP_ON_STDIN_EOF") == "1"
    server = AppServer(
        uvicorn.Config(
            app,
            host=settings.host,
            port=settings.port,
            timeout_graceful_shutdown=DESKTOP_REQUEST_DRAIN_SECONDS
            if stop_on_desktop_eof
            else None,
        )
    )
    if stop_on_desktop_eof:

        def stop_on_eof() -> None:
            try:
                sys.stdin.buffer.read()
            except OSError:
                log.warning("The desktop shutdown pipe closed with an I/O error")
            finally:
                server.should_exit = True

        Thread(target=stop_on_eof, daemon=True).start()
    server.run()


if __name__ == "__main__":  # pragma: no cover - exercised as a process
    main()
