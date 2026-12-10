#!/usr/bin/env python3
"""Fetch and verify the local sandbox's pinned files (#0400, #0401).

    python3 sandbox/fetch.py                 # Pyodide + this host's Deno
    python3 sandbox/fetch.py --pyodide-only  # what the Electron payload needs
    python3 sandbox/fetch.py --check         # offline: pins, cooldown, OSV list

Everything comes from `sandbox/manifest.json`. A download whose SHA-256 differs
from the pin is refused, and each wheel must also match the upstream
`pyodide-lock.json`. The vendored lock is trimmed to the pinned packages, so an
import of anything else fails with "No module named" instead of a fetch.
Standard library only: the Dockerfile and `make dev` both run it.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import platform
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
MANIFEST = HERE / "manifest.json"
DEFAULT_VENDOR = HERE / "vendor"
OSV_REQUIREMENTS = HERE / "requirements.txt"
STAMP = "VENDORED.json"
COOLDOWN_DAYS = 7


def load_manifest(path: Path = MANIFEST) -> dict:
    return json.loads(path.read_text())


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def download(url: str, expected: str) -> bytes:
    """Download into memory and refuse a digest mismatch."""
    with urllib.request.urlopen(url, timeout=120) as response:
        data = response.read()
    actual = sha256(data)
    if actual != expected:
        raise SystemExit(f"SHA-256 mismatch for {url}: {actual} != {expected}")
    return data


def osv_requirements(manifest: dict) -> str:
    """The vendored Python packages as a PyPI requirements file for OSV."""
    lines = [
        "# The vendored Pyodide packages, generated from sandbox/manifest.json by",
        "# sandbox/fetch.py --write-osv. Nothing installs from this file; the",
        "# supply-chain gate gives it to OSV Scanner (#0400).",
        *(
            f"{name}=={entry['version']}"
            for name, entry in sorted(manifest["pyodide"]["packages"].items())
        ),
    ]
    return "\n".join(lines) + "\n"


def check(manifest: dict, today: date | None = None) -> list[str]:
    """Offline checks the supply-chain gate runs. Returns the problems found."""
    problems: list[str] = []
    today = today or datetime.now(UTC).date()
    hexes: list[tuple[str, str]] = [
        ("pyodide tarball", manifest["pyodide"]["tarball"]["sha256"]),
        *(
            (f"pyodide {name}", digest)
            for name, digest in manifest["pyodide"]["core"].items()
        ),
        *(
            (f"package {name}", entry["sha256"])
            for name, entry in manifest["pyodide"]["packages"].items()
        ),
        *(
            (f"deno {key}", entry["sha256"])
            for key, entry in manifest["deno"]["assets"].items()
        ),
    ]
    for label, digest in hexes:
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            problems.append(f"{label}: not a SHA-256 hex digest")
    for name in ("pyodide", "deno"):
        published = date.fromisoformat(manifest[name]["published_at"])
        if (today - published).days < COOLDOWN_DAYS:
            problems.append(
                f"{name} {manifest[name]['version']} is inside the cooldown"
            )
    version = manifest["pyodide"]["version"]
    for url in (
        manifest["pyodide"]["tarball"]["url"],
        manifest["pyodide"]["package_base_url"],
    ):
        if version not in url:
            problems.append(f"{url} does not name pyodide {version}")
    if not OSV_REQUIREMENTS.is_file() or (
        OSV_REQUIREMENTS.read_text() != osv_requirements(manifest)
    ):
        problems.append(
            "sandbox/requirements.txt is stale; run sandbox/fetch.py --write-osv"
        )
    return problems


def _vendored_ok(directory: Path, files: dict[str, str]) -> bool:
    stamp = directory / STAMP
    if not stamp.is_file():
        return False
    try:
        recorded = json.loads(stamp.read_text())
    except json.JSONDecodeError:
        return False
    if recorded.get("files") != files:
        return False
    return all(
        (directory / name).is_file()
        and sha256((directory / name).read_bytes()) == digest
        for name, digest in files.items()
    )


def trimmed_lock(lock: dict, keep: set[str]) -> dict:
    """The upstream lock with only the vendored packages left in it."""
    return {
        **lock,
        "packages": {k: v for k, v in lock["packages"].items() if k in keep},
    }


def fetch_pyodide(manifest: dict, vendor: Path) -> Path:
    pin = manifest["pyodide"]
    target = vendor / "pyodide"
    tarball = download(pin["tarball"]["url"], pin["tarball"]["sha256"])
    core: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as archive:
        for name, digest in pin["core"].items():
            member = archive.extractfile(f"package/{name}")
            if member is None:
                raise SystemExit(f"pyodide tarball has no {name}")
            data = member.read()
            if sha256(data) != digest:
                raise SystemExit(f"SHA-256 mismatch for pyodide {name}")
            core[name] = data
    lock = json.loads(core["pyodide-lock.json"])
    wheels: dict[str, bytes] = {}
    for name, entry in pin["packages"].items():
        upstream = lock["packages"].get(name)
        if (
            upstream is None
            or upstream["file_name"] != entry["file"]
            or upstream["sha256"] != entry["sha256"]
            or upstream["version"] != entry["version"]
        ):
            raise SystemExit(f"{name} does not match the upstream pyodide-lock.json")
        missing = set(upstream.get("depends", [])) - set(pin["packages"])
        if missing:
            raise SystemExit(f"{name} depends on unpinned {sorted(missing)}")
        wheels[entry["file"]] = download(
            pin["package_base_url"] + entry["file"], entry["sha256"]
        )
    core["pyodide-lock.json"] = (
        json.dumps(trimmed_lock(lock, set(pin["packages"])), indent=1).encode() + b"\n"
    )
    outputs = {**core, **wheels}
    files = {name: sha256(data) for name, data in sorted(outputs.items())}
    if _vendored_ok(target, files):
        print(f"> pyodide {pin['version']}: already vendored at {target}")
        return target
    target.mkdir(parents=True, exist_ok=True)
    for stale in target.iterdir():
        if stale.is_file():
            stale.unlink()
    for name, data in outputs.items():
        (target / name).write_bytes(data)
    (target / STAMP).write_text(
        json.dumps({"pyodide": pin["version"], "files": files}, indent=2) + "\n"
    )
    size = sum(len(data) for data in outputs.values())
    print(f"> pyodide {pin['version']}: vendored {len(files)} files, {size} bytes")
    return target


def deno_asset_key(system: str, machine: str) -> str:
    os_name = {"darwin": "darwin", "linux": "linux", "windows": "windows"}.get(
        system.lower()
    )
    arch = {
        "arm64": "aarch64",
        "aarch64": "aarch64",
        "x86_64": "x86_64",
        "amd64": "x86_64",
    }.get(machine.lower())
    if os_name is None or arch is None:
        raise SystemExit(f"no pinned Deno for {system}/{machine}")
    return f"{os_name}-{arch}"


def fetch_deno(manifest: dict, vendor: Path, key: str | None = None) -> Path:
    pin = manifest["deno"]
    key = key or deno_asset_key(platform.system(), platform.machine())
    asset = pin["assets"].get(key)
    if asset is None:
        raise SystemExit(f"no pinned Deno for {key}")
    target = vendor / "deno"
    executable = "deno.exe" if key.startswith("windows-") else "deno"
    binary = target / executable
    stamp = target / STAMP
    if (
        binary.is_file()
        and stamp.is_file()
        and json.loads(stamp.read_text()) == {"version": pin["version"], "asset": asset}
    ):
        print(f"> deno {pin['version']}: already vendored at {binary}")
        return binary
    url = (
        f"https://github.com/denoland/deno/releases/download/v{pin['version']}/"
        f"{asset['file']}"
    )
    data = download(url, asset["sha256"])
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        binary.write_bytes(archive.read(executable))
    binary.chmod(0o755)
    stamp.write_text(json.dumps({"version": pin["version"], "asset": asset}) + "\n")
    print(f"> deno {pin['version']}: vendored {binary}")
    return binary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--vendor", type=Path, default=DEFAULT_VENDOR)
    parser.add_argument("--pyodide-only", action="store_true")
    parser.add_argument("--deno-only", action="store_true")
    parser.add_argument("--deno-asset", help="e.g. linux-x86_64; default this host")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--write-osv", action="store_true")
    args = parser.parse_args(argv)
    manifest = load_manifest()
    if args.write_osv:
        OSV_REQUIREMENTS.write_text(osv_requirements(manifest))
        return 0
    if args.check:
        problems = check(manifest)
        for problem in problems:
            print(f"sandbox manifest: {problem}", file=sys.stderr)
        return 1 if problems else 0
    with tempfile.TemporaryDirectory():
        if not args.deno_only:
            fetch_pyodide(manifest, args.vendor)
        if not args.pyodide_only:
            fetch_deno(manifest, args.vendor, args.deno_asset)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
