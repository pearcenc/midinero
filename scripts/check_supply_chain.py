#!/usr/bin/env python3
"""The shared local, CI, daily and pre-push supply-chain gate (#0361)."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import subprocess
import tempfile
import urllib.request
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PIN = ROOT / "scripts/osv-scanner.json"
# Reviewed, time-boxed advisory ignores; each entry expires (#0434).
OSV_CONFIG = ROOT / "scripts/osv-scanner.toml"
LOCKFILES = (
    "frontend/pnpm-lock.yaml",
    "desktop/pnpm-lock.yaml",
    "backend/uv.lock",
    # The vendored Pyodide packages, generated from sandbox/manifest.json (#0400).
    "sandbox/requirements.txt",
)


@dataclass(frozen=True)
class Gate:
    name: str
    command: tuple[str, ...]
    directory: Path


def scanner_asset(pin: dict[str, Any], system: str, machine: str) -> tuple[str, str]:
    """Select only explicitly pinned host binaries; no ambient scanner fallback."""
    arch = {
        "x86_64": "amd64",
        "amd64": "amd64",
        "arm64": "arm64",
        "aarch64": "arm64",
    }.get(machine.lower())
    key = f"{system.lower()}_{arch}"
    digest = pin["sha256"].get(key)
    if not digest or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError(f"No pinned OSV Scanner for {system}/{machine}")
    version = pin["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Invalid OSV Scanner version pin")
    if (datetime.now(UTC).date() - date.fromisoformat(pin["published_at"])).days < 7:
        raise ValueError("OSV Scanner is inside the seven-day release cooldown")
    return (
        f"https://github.com/google/osv-scanner/releases/download/v{version}/osv-scanner_{key}",
        digest,
    )


def file_digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def verified_scanner(pin: dict[str, Any], cache: Path) -> Path:
    """Recheck cached bytes on every invocation; download into a private temp file."""
    url, digest = scanner_asset(pin, platform.system(), platform.machine())
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = cache / f"osv-scanner-{pin['version']}-{digest}"
    if target.is_file() and file_digest(target) == digest:
        target.chmod(0o700)
        return target
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as temporary:
        partial = Path(temporary.name)
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                while chunk := response.read(1024 * 1024):
                    temporary.write(chunk)
        except BaseException:
            temporary.close()
            partial.unlink(missing_ok=True)
            raise
    try:
        if file_digest(partial) != digest:
            raise ValueError("OSV Scanner SHA-256 mismatch; refusing execution")
        partial.chmod(0o700)
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    return target


def project_gates(root: Path) -> tuple[Gate, ...]:
    backend = root / "backend"
    return (
        Gate(
            "backend lockfile + hashes",
            ("uv", "run", "--frozen", "python", "../scripts/check_lockfile.py"),
            backend,
        ),
        Gate(
            "backend seven-day cooldown",
            ("uv", "run", "--frozen", "python", "../scripts/check_cooldown.py"),
            backend,
        ),
        *(
            Gate(
                f"{name} frozen lockfile + cooldown",
                (
                    "pnpm",
                    "install",
                    "--frozen-lockfile",
                    "--lockfile-only",
                    "--ignore-scripts",
                ),
                root / name,
            )
            for name in ("frontend", "desktop")
        ),
        Gate("backend OSV audit", ("uv", "audit", "--locked"), backend),
        # Pinned digests, the seven-day cooldown, and an up-to-date OSV list
        # for the sandbox's Pyodide and Deno (#0400, #0401).
        Gate(
            "sandbox manifest pins + cooldown",
            ("python3", "sandbox/fetch.py", "--check"),
            root,
        ),
    )


def run_gate(gate: Gate) -> bool:
    print(f"Checking {gate.name}", flush=True)
    try:
        result = subprocess.run(
            gate.command, cwd=gate.directory, check=False, timeout=600
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"FAILED {gate.name}: {exc}", flush=True)
        return False
    if result.returncode:
        print(f"FAILED {gate.name} (exit {result.returncode})", flush=True)
        return False
    return True


def main() -> int:
    failures = [gate.name for gate in project_gates(ROOT) if not run_gate(gate)]
    try:
        pin = json.loads(PIN.read_text())
        cache = (
            Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
            / "midinero/osv-scanner"
        )
        scanner = verified_scanner(pin, cache)
        gate = Gate(
            "OSV committed dependency files",
            (
                str(scanner),
                "scan",
                "--config",
                str(OSV_CONFIG),
                "--format",
                "table",
                *LOCKFILES,
            ),
            ROOT,
        )
        if not run_gate(gate):
            failures.append(gate.name)
    except (ValueError, OSError) as exc:
        print(f"FAILED verified OSV Scanner: {exc}", flush=True)
        failures.append("verified OSV Scanner")
    if failures:
        print("Supply-chain gate failed: " + "; ".join(failures), flush=True)
        return 1
    print("Supply-chain gate passed", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
