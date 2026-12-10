"""Run the app on the bind it is configured for (story #0307).

``python -m app.serve`` is the one place that turns configuration into a
listening socket, so ``MIDINERO_HOST``/``MIDINERO_PORT`` cannot disagree with
what :mod:`app.bind` validated. A ``uvicorn --host`` typed by hand can; that is
why the container entrypoint uses this module rather than passing its own flags.
``--desktop-port`` reads the stored localhost port for the Electron launcher
from the app-wide settings file; it does not open a listener (#0389, #0425).
"""

from __future__ import annotations

import os
import sys
from threading import Thread

import uvicorn

from app.config import settings


def desktop_port() -> int:
    """The desktop's stored port, from the settings file, before anything serves.

    The port is app-wide (#0425), so this reads no database; it creates the
    settings file with defaults if it is missing.
    """
    from app import settings_file  # noqa: PLC0415

    settings_file.ensure()
    return int(settings_file.values()["desktop_port"])


def main() -> None:
    """Serve the application on the configured host and port."""
    if sys.argv[1:] == ["--desktop-port"]:
        print(desktop_port())
        return
    if os.environ.get("MIDINERO_DESKTOP_STOP_ON_STDIN_EOF") == "1":
        server = uvicorn.Server(
            uvicorn.Config("app.main:app", host=settings.host, port=settings.port)
        )

        def stop_on_eof() -> None:
            sys.stdin.buffer.read()
            server.should_exit = True

        Thread(target=stop_on_eof, daemon=True).start()
        server.run()
        return
    uvicorn.run("app.main:app", host=settings.host, port=settings.port)


if __name__ == "__main__":  # pragma: no cover - exercised as a process
    main()
