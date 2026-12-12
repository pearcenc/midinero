#!/usr/bin/env python3
"""Build a per-user installer from a Windows x64 bundle (#0352)."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import urllib.request
from datetime import UTC, date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLCHAIN = ROOT / "desktop" / "installer" / "toolchain.json"
VERSION = re.compile(r"\d+\.\d+\.\d+")


def bundle_version(bundle: Path) -> str:
    """Refuse an incomplete or wrongly versioned input before running tooling."""
    for name in (
        "midinero.exe",
        "resources/payload.json",
        "resources/app.asar",
        "bundle.json",
    ):
        if not (bundle / name).is_file():
            raise ValueError(f"Missing bundle file: {name}")
    package = json.loads((bundle / "bundle.json").read_text())
    if (
        package.get("schema_version") != 1
        or package.get("platform") != "win32"
        or package.get("arch") != "x64"
    ):
        raise ValueError("Installer requires a Windows x64 bundle")
    version = package.get("app_version", "")
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError("Bundle version must be a plain semantic version")
    payload = json.loads((bundle / "resources/payload.json").read_text())
    # The compiler runs only on Windows; every native payload must match it.
    for name in ("resources/runtime/python.exe", "resources/jre/bin/java.exe"):
        if not (bundle / name).is_file():
            raise ValueError(f"Missing Windows payload file: {name}")
    if not payload:
        raise ValueError("The runtime payload manifest is empty")
    return version


def checked_download(url: str, digest: str, destination: Path) -> None:
    """Only verified compiler bytes may be executed; remove a failed download."""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid pinned compiler SHA-256")
    try:
        with (
            urllib.request.urlopen(url, timeout=60) as response,
            destination.open("wb") as out,
        ):
            while chunk := response.read(1024 * 1024):
                out.write(chunk)
        with destination.open("rb") as downloaded:
            if hashlib.file_digest(downloaded, "sha256").hexdigest() != digest:
                raise ValueError("Installer compiler SHA-256 mismatch")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def build(bundle: Path, output: Path, *, test_install: bool = False) -> Path:
    version = bundle_version(bundle)
    pin = json.loads(TOOLCHAIN.read_text())
    if (datetime.now(UTC).date() - date.fromisoformat(pin["published_at"])).days < 7:
        raise ValueError("Installer compiler is inside the seven-day cooldown")
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="midinero-installer-compiler-"
    ) as directory:
        work = Path(directory)
        setup = work / "compiler-setup.exe"
        checked_download(pin["url"], pin["sha256"], setup)
        compiler = work / "compiler"
        # Inno's documented portable mode writes no tool uninstall registration.
        subprocess.run(
            [
                str(setup),
                "/PORTABLE=1",
                "/CURRENTUSER",
                "/VERYSILENT",
                "/SUPPRESSMSGBOXES",
                "/NORESTART",
                f"/DIR={compiler}",
            ],
            check=True,
        )
        command = [
            str(compiler / "ISCC.exe"),
            f"/DBundleDir={bundle.resolve()}",
            f"/DAppVersion={version}",
            f"/DOutputDir={output.resolve()}",
        ]
        if test_install:
            command.append("/DTestInstall=1")
        subprocess.run(
            [*command, str(ROOT / "desktop/installer/windows.iss")], check=True
        )
    artifact = output / f"midinero-{version}-windows-x64-setup.exe"
    with artifact.open("rb") as built:
        digest = hashlib.file_digest(built, "sha256").hexdigest()
    artifact.with_suffix(".exe.sha256").write_text(
        f"{digest}  {artifact.name}\n", encoding="ascii", newline="\n"
    )
    artifact.with_suffix(".exe.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "app_version": version,
                "test_install": test_install,
                "sha256": digest,
                "compiler_version": pin["version"],
                "compiler_sha256": pin["sha256"],
            },
            indent=2,
        )
        + "\n"
    )
    return artifact


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--bundle", type=Path, default=ROOT / "desktop/dist/midinero-win32-x64"
    )
    parser.add_argument("--output", type=Path, default=ROOT / "desktop/dist/installers")
    parser.add_argument(
        "--test-install",
        action="store_true",
        help="Use an isolated installer identity for verification",
    )
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("The Windows installer must be built on Windows")
    try:
        print(
            f"installer: {build(args.bundle, args.output, test_install=args.test_install)}"
        )
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
