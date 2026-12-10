#!/usr/bin/env python3
"""Opt in to the committed hooks without replacing an existing hook setup (#0361)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def install(root: Path) -> None:
    current = subprocess.run(
        ["git", "config", "--get", "core.hooksPath"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if current.returncode not in (0, 1):
        raise ValueError("Could not read the current Git hooks configuration")
    existing = current.stdout.strip()
    if existing == ".githooks":
        print("Committed hooks already enabled")
        return
    if existing:
        raise ValueError(
            "An existing core.hooksPath is configured; integrate the supply-chain pre-push command into that setup instead"
        )
    hook = subprocess.check_output(
        ["git", "rev-parse", "--git-path", "hooks/pre-push"], cwd=root, text=True
    ).strip()
    candidate = Path(hook)
    if not candidate.is_absolute():
        candidate = root / candidate
    if candidate.exists() or candidate.is_symlink():
        raise ValueError(
            "An existing pre-push hook is installed; integrate it before opting in"
        )
    subprocess.run(
        ["git", "config", "--local", "core.hooksPath", ".githooks"],
        cwd=root,
        check=True,
    )
    print("Committed pre-push hook enabled for this checkout")


def main() -> int:
    try:
        install(ROOT)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
