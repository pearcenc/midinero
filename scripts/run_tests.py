"""Run the native test gate and its individual suites from the checkout."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

from disposable_db import (
    require_disposable,
    require_disposable_file,
    require_disposable_settings,
)

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
SANDBOX = ROOT / "sandbox"
PYTHON = sys.executable

DERIVATIONS = (
    "app/money.py",
    "app/columns.py",
    "app/ofx.py",
    "app/balance.py",
    "app/heloc.py",
    "app/importplan.py",
    "app/ledger.py",
    "app/cadence.py",
    "app/recurring.py",
    "app/forecast.py",
    "app/matching.py",
    "app/autolabel.py",
    "app/spending.py",
    "app/budget.py",
    "app/report_review.py",
    "app/report_frame.py",
    "app/report_protocol.py",
    "app/mnymoney/schema.py",
    "app/mnymoney/bills.py",
    "app/memory.py",
    "app/identity.py",
    "app/bind.py",
    "app/chat_uploads.py",
    "app/demo_household.py",
)


@contextmanager
def test_workspace(prefix: str) -> Iterator[tuple[Path, dict[str, str]]]:
    with (
        tempfile.TemporaryDirectory(prefix="midinero-test-") as directory,
        ExitStack() as reservations,
    ):
        work = Path(directory)
        database = require_disposable_file(
            Path(
                os.environ.get(
                    f"MIDINERO_{prefix}_DATABASE_FILE", work / "suite.test.db"
                )
            ).absolute()
        )
        settings = require_disposable_settings(
            Path(
                os.environ.get(
                    f"MIDINERO_{prefix}_SETTINGS_FILE", work / "settings.test.json"
                )
            ).absolute()
        )
        url = require_disposable(f"sqlite+aiosqlite:///{database.as_posix()}")
        # Reserve both paths before resetting either one. Backend and browser
        # runs can use the same overrides even though their env names differ.
        for path in (database, settings):
            marker = path.with_name(f"{path.name}.test-run")
            marker.parent.mkdir(parents=True, exist_ok=True)
            try:
                marker.mkdir()
            except FileExistsError as exc:
                raise RuntimeError(
                    f"test path already reserved: {path} ({marker})"
                ) from exc
            reservations.callback(marker.rmdir)
        env = {
            **os.environ,
            "MIDINERO_APP_DIR": str(work),
            "MIDINERO_DATABASE_URL": url,
            "MIDINERO_SETTINGS_FILE": str(settings),
            "MIDINERO_DISPOSABLE_ONLY": "1",
        }

        def remove_files() -> None:
            for path in (
                database,
                settings,
                *(Path(f"{database}{suffix}") for suffix in ("-wal", "-shm", ".lock")),
            ):
                path.unlink(missing_ok=True)
            sandbox = database.with_name(f"{database.stem}-sandbox")
            if sandbox.exists():
                shutil.rmtree(sandbox)

        def reset() -> None:
            # Windows may briefly keep a database handle open after its owner exits.
            deadline = time.monotonic() + 5
            while True:
                try:
                    remove_files()
                    return
                except PermissionError as exc:
                    if getattr(exc, "winerror", None) not in (32, 33):
                        raise
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)

        reset()
        try:
            print(f"> test database: {database}", flush=True)
            run([PYTHON, "-m", "app.migrate"], cwd=BACKEND, env=env)
            yield work, env
        finally:
            reset()


def stop(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        # Playwright and Electron can own other processes on Windows.
        subprocess.run(
            ["taskkill.exe", "/pid", str(process.pid), "/t", "/f"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            process.kill()
        else:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        process.wait()


@contextmanager
def child(command: list[str], **kwargs) -> Iterator[subprocess.Popen]:
    with subprocess.Popen(
        command,
        start_new_session=os.name != "nt",
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        **kwargs,
    ) as process:
        try:
            yield process
        finally:
            stop(process)


def run(command: list[str], **kwargs) -> None:
    with child(command, **kwargs) as process:
        if status := process.wait():
            raise subprocess.CalledProcessError(status, command)


def backend(args: list[str]) -> None:
    with test_workspace("TEST") as (work, env):
        env["COVERAGE_FILE"] = str(work / ".coverage")

        def coverage(*args: str) -> None:
            run([PYTHON, "-m", "coverage", *args], cwd=BACKEND, env=env)

        coverage(
            "run",
            "-m",
            "pytest",
            "--durations=20",
            "-rs",
            "-o",
            "faulthandler_timeout=120",
            *args,
        )
        coverage("report", "-m", "--fail-under=90")
        report = work / "coverage.json"
        coverage("json", "-o", str(report), "--fail-under=0")
        files = json.loads(report.read_text(encoding="utf-8"))["files"]
        by_path = {
            Path(path).as_posix(): entry["summary"] for path, entry in files.items()
        }
        failures = [
            path
            for path in DERIVATIONS
            if path not in by_path
            or by_path[path]["missing_lines"]
            or by_path[path]["missing_branches"]
        ]
        if failures:
            raise RuntimeError(
                "Missing 100% line and branch coverage: " + ", ".join(failures)
            )


@contextmanager
def server(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    log: Path,
    ready: str,
    endpoint: str = "",
) -> Iterator[str]:
    with (
        log.open("wb") as stream,
        child(
            command, cwd=cwd, env=env, stdout=stream, stderr=subprocess.STDOUT
        ) as process,
    ):
        deadline = time.monotonic() + 90
        while process.poll() is None and time.monotonic() < deadline:
            output = log.read_text(encoding="utf-8", errors="replace")
            if match := re.search(ready, output):
                url = match[1].rstrip("/")
                try:
                    with urllib.request.urlopen(url + endpoint, timeout=1):
                        break
                except OSError:
                    pass
            time.sleep(0.2)
        else:
            raise RuntimeError(
                f"{log.stem} did not start:\n"
                + log.read_text(encoding="utf-8", errors="replace")
            )
        print(f"> {log.stem} ready at {url}", flush=True)
        yield url


def e2e(args: list[str]) -> None:
    with test_workspace("E2E") as (work, env), ExitStack() as servers:
        env["MIDINERO_TEST_MODE"] = "1"
        backend_url = servers.enter_context(
            server(
                [
                    PYTHON,
                    "-m",
                    "uvicorn",
                    "app.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "0",
                ],
                cwd=BACKEND,
                env=env,
                log=work / "backend.log",
                ready=r"Uvicorn running on (http://127\.0\.0\.1:\d+)",
                endpoint="/health",
            )
        )
        frontend_url = servers.enter_context(
            server(
                ["node", "e2e/serve.mjs", str(work / "vite-cache")],
                cwd=FRONTEND,
                env={**env, "MIDINERO_API_TARGET": backend_url, "FORCE_COLOR": "0"},
                log=work / "frontend.log",
                ready=r"Vite listening on (http://127\.0\.0\.1:\d+)",
            )
        )
        run(
            ["node", "node_modules/@playwright/test/cli.js", "test", *args],
            cwd=FRONTEND,
            env={
                **env,
                "MIDINERO_E2E_API_TARGET": backend_url,
                "MIDINERO_E2E_BASE_URL": frontend_url,
            },
        )


def sandbox(args: list[str]) -> None:
    sys.path.insert(0, str(BACKEND))
    from app.config import Settings
    from app.sandbox_hosts import deno_command

    run([PYTHON, str(SANDBOX / "fetch.py")], cwd=ROOT)
    command = deno_command(
        Settings(_env_file=None, sandbox_dir=str(SANDBOX), sandbox_deno="")
    )
    executable, _, *flags, _heap_limit, _host = command
    run(
        [executable, "test", *flags, *args, str(SANDBOX / "tests")],
        cwd=ROOT,
        env={**os.environ, "DENO_NO_UPDATE_CHECK": "1"},
    )


def frontend(args: list[str]) -> None:
    run(["node", "node_modules/vitest/vitest.mjs", "run", *args], cwd=FRONTEND)


def desktop(args: list[str]) -> None:
    run(["node", str(ROOT / "scripts" / "run-desktop-tests.mjs"), *args], cwd=ROOT)


SUITES = {
    "sandbox": sandbox,
    "backend": backend,
    "frontend": frontend,
    "e2e": e2e,
    "desktop": desktop,
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", nargs="?", default="all", choices=["all", *SUITES])
    parser.add_argument(
        "args", nargs=argparse.REMAINDER, help="arguments for an individual suite"
    )
    options = parser.parse_args()
    if options.suite == "all" and options.args:
        parser.error("pass test arguments to an individual suite")
    suites = (
        SUITES if options.suite == "all" else {options.suite: SUITES[options.suite]}
    )
    results = {}
    for name, suite in suites.items():
        print(f"\n=== {name} ===", flush=True)
        try:
            suite(options.args)
            results[name] = "passed"
        except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
            print(f"{name}: {exc}", file=sys.stderr, flush=True)
            results[name] = "failed"
    print("\n" + "\n".join(f"{name}: {result}" for name, result in results.items()))
    return int("failed" in results.values())


if __name__ == "__main__":
    # Give CI cancellation the same cleanup path as Ctrl+C.
    def interrupt(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
