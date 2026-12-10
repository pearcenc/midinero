#!/usr/bin/env python3
"""AC.1 lockfile gate for the backend.

Asserts that:
  1. ``uv lock --check`` reports the lockfile is up to date and valid, and
  2. every pinned package entry in ``uv.lock`` carries SHA-256 ``hash`` values
     (the checksum/hash pinning requirement — native to ``uv.lock``).

``uv sync --frozen`` always re-verifies these hashes at install time; this gate
is a fast, explicit check that the committed lockfile is both current and
hash-pinned. Exit 0 = pass, non-zero = fail.

The pure ``find_missing_hashes`` helper is unit-testable; the CLI shells out to
``uv lock --check``.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from typing import Sequence

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - unreachable on 3.14
    tomllib = None  # type: ignore[assignment]

DEFAULT_BACKEND = Path(__file__).resolve().parents[1] / "backend"


def _entry_hashes(entry: dict[str, object]) -> list[str]:
    """Collect sha256 hashes for a package from its sdist and wheels."""
    hashes: list[str] = []
    sdist = entry.get("sdist")
    if isinstance(sdist, dict) and isinstance(sdist.get("hash"), str):
        hashes.append(sdist["hash"])
    wheels = entry.get("wheels")
    if isinstance(wheels, list):
        for wheel in wheels:
            if isinstance(wheel, dict) and isinstance(wheel.get("hash"), str):
                hashes.append(wheel["hash"])
    return hashes


def find_missing_hashes(data: dict[str, object]) -> list[str]:
    """Return the names of pinned packages that are missing SHA-256 hashes.

    A package fetched from the package index (``source.registry``) must carry at
    least one ``sha256:`` hash across its ``sdist``/``wheels``. Workspace /
    editable / virtual entries (e.g. the project itself) are not hash-gated.
    """
    missing: list[str] = []
    raw = data.get("package")
    if not isinstance(raw, list):
        return missing
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        source = entry.get("source")
        if not isinstance(source, dict) or "registry" not in source:
            continue
        hashes = _entry_hashes(entry)
        if not hashes or not all(
            isinstance(h, str) and h.startswith("sha256:") for h in hashes
        ):
            missing.append(str(entry.get("name", "<unnamed>")))
    return missing


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AC.1 backend lockfile gate")
    parser.add_argument(
        "--backend",
        type=Path,
        default=DEFAULT_BACKEND,
        help="backend directory containing uv.lock",
    )
    args = parser.parse_args(argv)

    if tomllib is None:  # pragma: no cover
        print("error: tomllib unavailable", file=sys.stderr)
        return 2

    # 1. uv lock --check
    proc = subprocess.run(
        ["uv", "lock", "--check"],
        cwd=args.backend,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        print("uv lock --check FAILED:", file=sys.stderr)
        if proc.stdout:
            print(proc.stdout, file=sys.stderr)
        if proc.stderr:
            print(proc.stderr, file=sys.stderr)
        return 1
    print("uv lock --check: OK")

    # 2. hash pinning
    lockfile = args.backend / "uv.lock"
    if not lockfile.exists():
        print(f"error: {lockfile} not found", file=sys.stderr)
        return 2
    with open(lockfile, "rb") as fh:
        data = tomllib.load(fh)
    missing = find_missing_hashes(data)
    if missing:
        print(
            "hash pinning FAILED; missing sha256 hashes: "
            f"{', '.join(missing)}",
            file=sys.stderr,
        )
        return 1

    print(f"hash pinning: OK ({_package_count(data)} package(s) checked)")
    return 0


def _package_count(data: dict[str, object]) -> int:
    raw = data.get("package")
    return len(raw) if isinstance(raw, list) else 0


if __name__ == "__main__":
    raise SystemExit(main())
