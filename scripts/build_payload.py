#!/usr/bin/env python3
"""Assemble the desktop app's self-contained runtime payload (story #0313).

The backend is not a file you can copy. It needs a Python 3.14 interpreter, the
locked dependency set, the Alembic revisions **as files**, the built
`frontend/dist`, and — for `.mny` import — a Java runtime, five digest-pinned
JARs and a compiled class. This script produces all of it under one directory
that `desktop/src/backend.js` already knows the shape of.

**How Python is carried, decided here: a standalone CPython, not a freezer.**
`uv python install` fetches a python-build-standalone distribution, checksum-
verified, and the locked dependencies are installed into it from
`uv export --locked` — so the payload is built from the committed lockfile and a
stale one fails the build. The tree is relocatable, which is the property that
matters for something copied to another directory. A freezing bundler
(PyInstaller) would have to be told about every dynamic import in `pydantic-ai`,
`uvicorn` and `fastapi`, about the Alembic revision files and about
`decoder-jars.json` — the classic bundler failure this story exists to avoid —
and it would put a second resolver between `uv.lock` and what ships.

**The JRE is `jlink`ed, not copied.** A full JDK is ~300 MB; the decoder needs
five modules, which is ~50 MB — and unlike a system JRE it is a known, pinned
set of bytes. `javac` and Maven are build-time only: the JARs are fetched,
verified against `decoder-jars.json` and compiled here, so a digest mismatch
fails the build rather than surfacing when somebody imports their financial
file.

Usage: `python3 scripts/build_payload.py [--output DIR]`, or `make payload`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNTIME_PIN = REPO_ROOT / "desktop" / "runtime.json"
DEFAULT_OUTPUT = REPO_ROOT / "desktop" / "payload"

#: The licence and notice files a JAR is expected to carry, in the places the
#: Apache and Bouncy Castle packagings put them.
_LICENCE_NAMES = ("LICENSE", "LICENSE.txt", "NOTICE", "NOTICE.txt", "LICENSE.html")


@dataclass(frozen=True)
class Layout:
    """Where each piece of the payload goes.

    The names are `desktop/src/backend.js`'s: a packaged shell resolves
    `<resources>/runtime/bin/python3` and `<resources>/backend`, so these are
    the two halves of one contract and a rename has to change both.
    """

    root: Path
    platform: str = sys.platform

    @property
    def python_root(self) -> Path:
        return self.root / "runtime"

    @property
    def python(self) -> Path:
        if self.platform == "win32":
            return self.python_root / "python.exe"
        return self.python_root / "bin" / "python3"

    @property
    def jre(self) -> Path:
        return self.root / "jre"

    @property
    def java(self) -> Path:
        return self.jre / "bin" / ("java.exe" if self.platform == "win32" else "java")

    @property
    def backend(self) -> Path:
        return self.root / "backend"

    @property
    def frontend(self) -> Path:
        return self.root / "frontend"

    @property
    def decoder(self) -> Path:
        return self.root / "decoder"

    @property
    def codex(self) -> Path:
        return (
            self.root / "codex" / ("codex.exe" if self.platform == "win32" else "codex")
        )

    @property
    def sandbox(self) -> Path:
        return self.root / "sandbox"

    @property
    def licenses(self) -> Path:
        return self.root / "licenses"

    @property
    def manifest(self) -> Path:
        return self.root / "payload.json"


def load_pin(path: Path = RUNTIME_PIN) -> dict:
    """The committed pin file. Pure; the build reads nothing else about versions."""
    return json.loads(path.read_text(encoding="utf-8"))


def python_request(pin: dict) -> str:
    """What `uv python install` is asked for — an exact version, never a range."""
    return f"{pin['python']['implementation']}-{pin['python']['version']}"


def codex_asset(pin: dict, system: str, machine: str) -> dict[str, str]:
    """The one verified release artifact for this payload target (#0355)."""
    platform_name = {"darwin": "macos", "linux": "linux", "win32": "windows"}.get(
        system
    )
    arch = {"arm64": "aarch64", "ARM64": "aarch64", "AMD64": "x86_64"}.get(
        machine, machine
    )
    asset = pin["codex"]["assets"].get(f"{platform_name}-{arch}")
    if asset is None:
        raise RuntimeError("no pinned Codex CLI for this platform")
    return asset


def build_codex(layout: Layout, pin: dict) -> None:
    """Fetch one pinned release tarball and copy only its expected binary."""
    asset = codex_asset(pin, layout.platform, platform.machine())
    version = pin["codex"]["version"]
    url = (
        f"https://github.com/openai/codex/releases/download/rust-v{version}/"
        f"{asset['file']}"
    )
    print("> codex: verified release CLI")
    layout.codex.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=layout.root) as directory:
        archive_path = Path(directory) / "codex.tar.gz"
        digest = hashlib.sha256()
        try:
            with (
                urllib.request.urlopen(url, timeout=120) as response,
                archive_path.open("wb") as output,
            ):
                while chunk := response.read(1024 * 1024):
                    digest.update(chunk)
                    output.write(chunk)
        except OSError as exc:
            raise RuntimeError("could not fetch the pinned Codex CLI") from exc
        if digest.hexdigest() != asset["sha256"]:
            raise RuntimeError("Codex CLI release checksum mismatch")
        expected = asset["file"].removesuffix(".tar.gz")
        with tarfile.open(archive_path, "r:gz") as archive:
            member = next(
                (item for item in archive if item.name == expected and item.isfile()),
                None,
            )
            if member is None or (source := archive.extractfile(member)) is None:
                raise RuntimeError("Codex CLI archive has no expected binary")
            with source, layout.codex.open("wb") as output:
                shutil.copyfileobj(source, output)
    layout.codex.chmod(0o755)


def jlink_arguments(pin: dict, output: Path) -> list[str]:
    """The `jlink` invocation, module set first.

    `--strip-debug`/`--no-header-files`/`--no-man-pages` are what take the image
    from a JDK's size to a runtime's; the modules are the pin file's, not
    recomputed, so widening the set is a diff somebody reviews.
    """
    return [
        "jlink",
        "--add-modules",
        ",".join(pin["jre"]["modules"]),
        "--strip-debug",
        "--no-header-files",
        "--no-man-pages",
        "--compress=zip-6",
        "--output",
        str(output),
    ]


def feature_version(version_output: str) -> int:
    """The JDK major version, from `java -version` or `jlink --version` output.

    `21.0.11` and `21` both answer 21; anything else raises, because a build
    against the wrong JDK produces an image that runs and then fails on a class
    file version nobody was looking for.
    """
    match = re.search(r"(\d+)", version_output)
    if not match:
        raise ValueError(f"no version in {version_output!r}")
    return int(match.group(1))


def _run(command: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    printable = " ".join(command[:3])
    print(f"  $ {printable}{' …' if len(command) > 3 else ''}")
    return subprocess.run(command, check=True, text=True, **kwargs)


def child_environment(layout: Layout, *, build_tools: bool) -> dict[str, str]:
    """The OS variables Windows subprocesses need, without unrelated settings."""
    if layout.platform != "win32":
        path = (
            os.environ.get("PATH", "/usr/bin:/bin") if build_tools else "/usr/bin:/bin"
        )
        return {"PATH": path, "PYTHONDONTWRITEBYTECODE": "1"}
    keys = ("SystemRoot", "WINDIR", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA")
    environment = {key: os.environ[key] for key in keys if key in os.environ}
    if build_tools:
        environment["PATH"] = os.environ.get("PATH", "")
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return environment


def build_python(layout: Layout, pin: dict) -> None:
    """A standalone CPython with the locked dependencies installed into it."""
    print("> python: a standalone interpreter, from the committed lockfile")
    install_dir = layout.root / ".python-install"
    shutil.rmtree(install_dir, ignore_errors=True)
    _run(
        [
            "uv",
            "python",
            "install",
            "--install-dir",
            str(install_dir),
            python_request(pin),
        ]
    )
    # Ask uv for its installed path: Linux distributions use a libc suffix (#0372).
    found = _run(
        [
            "uv",
            "python",
            "find",
            "--managed-python",
            "--system",
            "--no-project",
            "--no-python-downloads",
            "--resolve-links",
            python_request(pin),
        ],
        env={**os.environ, "UV_PYTHON_INSTALL_DIR": str(install_dir)},
        capture_output=True,
    )
    interpreter = Path(found.stdout.strip()).resolve()
    tree = (
        interpreter.parent if layout.platform == "win32" else interpreter.parent.parent
    )
    if not interpreter.is_file() or tree.parent != install_dir.resolve():
        raise RuntimeError(
            f"interpreter is outside the payload install directory: {interpreter}"
        )
    shutil.rmtree(layout.python_root, ignore_errors=True)
    shutil.move(str(tree), str(layout.python_root))
    shutil.rmtree(install_dir, ignore_errors=True)

    requirements = layout.root / "requirements.txt"
    # `--locked` is the gate: it fails if uv.lock is not current for
    # pyproject.toml, so a payload cannot be built from a stale lockfile.
    exported = _run(
        [
            "uv",
            "export",
            "--locked",
            "--no-dev",
            "--no-emit-project",
            "--format",
            "requirements-txt",
        ],
        cwd=REPO_ROOT / "backend",
        capture_output=True,
    )
    requirements.write_text(exported.stdout, encoding="utf-8")
    _run(
        [
            "uv",
            "pip",
            "install",
            "--python",
            str(layout.python),
            # The managed interpreter marks itself externally managed; this
            # payload *is* its own environment, so there is nothing to protect.
            "--break-system-packages",
            # Every wheel is checked against uv.lock's sha256 before it lands.
            "--require-hashes",
            "--requirement",
            str(requirements),
        ]
    )
    requirements.unlink()
    if layout.platform == "win32":
        # Force the packaged fallback even when the build host has zone files.
        environment = child_environment(layout, build_tools=False)
        environment["PYTHONTZPATH"] = ""
        _run(
            [
                str(layout.python),
                "-c",
                "from zoneinfo import ZoneInfo; ZoneInfo('America/New_York')",
            ],
            env=environment,
        )


def build_backend(layout: Layout) -> None:
    """The application, the migrations as files, and the decoder's lockfile.

    `alembic.ini` sets `script_location = %(here)s/alembic` and
    `app/schema_version.py` reads the chain through `ScriptDirectory`, so the
    revision *files* are load-bearing: without them the app refuses to serve.
    """
    print("> backend: the app, the alembic revisions, alembic.ini")
    shutil.rmtree(layout.backend, ignore_errors=True)
    layout.backend.mkdir(parents=True)
    source = REPO_ROOT / "backend"
    shutil.copytree(
        source / "app",
        layout.backend / "app",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    shutil.copytree(
        source / "alembic",
        layout.backend / "alembic",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    shutil.copy2(source / "alembic.ini", layout.backend / "alembic.ini")


def build_frontend(layout: Layout) -> None:
    print("> frontend: the built SPA")
    dist = REPO_ROOT / "frontend" / "dist"
    if not (dist / "index.html").is_file():
        raise RuntimeError(f"no built frontend at {dist}; run `make desktop-build`")
    shutil.rmtree(layout.frontend, ignore_errors=True)
    shutil.copytree(dist, layout.frontend)


#: The harness files the Electron host serves; Deno's host script is not needed.
SANDBOX_HARNESS = ("page.mjs", "runner.mjs", "worker.mjs")


def build_sandbox(layout: Layout) -> None:
    """The local Python sandbox (#0403): the harness and the pinned Pyodide.

    Fetched and SHA-256-verified against `sandbox/manifest.json` by the same
    script `make sandbox-fetch` runs. No Deno: the desktop runs the harness in
    Electron's own renderer.
    """
    print("> sandbox: the harness and the verified Pyodide files")
    shutil.rmtree(layout.sandbox, ignore_errors=True)
    (layout.sandbox / "vendor").mkdir(parents=True)
    for name in SANDBOX_HARNESS:
        shutil.copy2(REPO_ROOT / "sandbox" / name, layout.sandbox / name)
    subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "sandbox" / "fetch.py"),
            "--pyodide-only",
            "--vendor",
            str(layout.sandbox / "vendor"),
        ],
        check=True,
    )


def build_decoder(layout: Layout) -> None:
    """Fetch, digest-verify and compile the decoder, using the payload's Python.

    Run through the payload's own interpreter rather than the checkout's: it is
    the one that will read `decoder-jars.json` at runtime, so this also proves
    the file arrived.
    """
    print("> decoder: five pinned JARs, verified, and MnyDump compiled")
    shutil.rmtree(layout.decoder, ignore_errors=True)
    layout.decoder.mkdir(parents=True)
    decoder_environment = child_environment(layout, build_tools=True)
    decoder_environment.update(
        MIDINERO_DECODER_DIR=str(layout.decoder), PYTHONDONTWRITEBYTECODE="1"
    )
    _run(
        [str(layout.python), "-m", "app.mnymoney.build"],
        cwd=layout.backend,
        env=decoder_environment,
    )


def build_jre(layout: Layout, pin: dict) -> None:
    print("> jre: a jlink image of the modules the decoder actually uses")
    found = feature_version(
        subprocess.run(
            ["jlink", "--version"], check=True, capture_output=True, text=True
        ).stdout
    )
    expected = pin["jre"]["feature_version"]
    if found != expected:
        raise RuntimeError(
            f"jlink is JDK {found}, and desktop/runtime.json pins {expected}"
        )
    shutil.rmtree(layout.jre, ignore_errors=True)
    _run(jlink_arguments(pin, layout.jre))


def jar_licences(decoder: Path) -> dict[str, str]:
    """Each bundled JAR mapped to the SPDX licence `decoder-jars.json` pins."""
    lock = json.loads(
        (REPO_ROOT / "backend" / "app" / "mnymoney" / "decoder-jars.json").read_text(
            encoding="utf-8"
        )
    )
    missing = [
        jar["file"]
        for jar in lock["jars"]
        if not (decoder / "vendor" / jar["file"]).is_file()
    ]
    if missing:
        raise RuntimeError(f"pinned JARs are not in the payload: {missing}")
    return {jar["file"]: jar["license"] for jar in lock["jars"]}


def copy_runtime_notices(destination: Path) -> None:
    """Carry the app license and the notices for the shipped runtimes."""
    sources = REPO_ROOT / "licenses"
    shutil.copy2(REPO_ROOT / "LICENSE", destination / "midinero-LICENSE")
    shutil.copy2(sources / "THIRD-PARTY.txt", destination)
    for component in ("codex", "pyodide"):
        shutil.copytree(sources / component, destination / component)


def collect_licences(layout: Layout) -> dict[str, list[str]]:
    """Carry every bundled JAR's attribution, and refuse a payload without it.

    The bundle redistributes five JARs and a Java runtime. Confirming that is
    allowed and carrying what each one requires is cheap now and expensive to
    retrofit, which is why it is a build step and not a task — and why a JAR
    whose text cannot be produced **fails the build**.

    Three of the five ship nothing usable in `META-INF/`. Bouncy Castle keeps
    its licence in a class, which is printed with the bundle's own JRE; the two
    `jackcess` artifacts declare Apache-2.0 in their POMs and ship no copy, so
    they are attributed against the Apache-2.0 text `commons-lang3` does ship
    rather than against a text fetched from anywhere.
    """
    print("> licences: the attribution the bundle is required to carry")
    shutil.rmtree(layout.licenses, ignore_errors=True)
    layout.licenses.mkdir(parents=True)
    copy_runtime_notices(layout.licenses)
    declared = jar_licences(layout.decoder)
    carried: dict[str, list[str]] = {}

    for jar in sorted((layout.decoder / "vendor").glob("*.jar")):
        files: list[str] = []
        with zipfile.ZipFile(jar) as archive:
            for name in archive.namelist():
                base = name.rsplit("/", 1)[-1]
                if name.startswith("META-INF/") and base in _LICENCE_NAMES:
                    target = layout.licenses / f"{jar.stem}-{base}"
                    target.write_bytes(archive.read(name))
                    files.append(target.name)
        if not files and declared[jar.name] == "MIT":
            files.append(_bouncy_castle_licence(layout, jar))
        carried[jar.name] = files

    # The Apache-2.0 text to attribute a POM-only artifact against has to come
    # from an artifact that actually declares Apache-2.0 — not merely from the
    # first file whose name looks right.
    apache = next(
        (
            name
            for jar_name, names in sorted(carried.items())
            if declared[jar_name] == "Apache-2.0"
            for name in names
            if name.endswith("LICENSE.txt")
        ),
        None,
    )
    unattributed = []
    for jar_name, files in carried.items():
        if files:
            continue
        if declared[jar_name] == "Apache-2.0" and apache:
            carried[jar_name] = [apache]
        else:
            unattributed.append(jar_name)
    if unattributed:
        raise RuntimeError(f"no licence text for: {unattributed}")

    (layout.licenses / "THIRD-PARTY.md").write_text(
        _third_party_text(carried, declared), encoding="utf-8"
    )
    return carried


def _bouncy_castle_licence(layout: Layout, jar: Path) -> str:
    """Bouncy Castle keeps its licence in `org.bouncycastle.LICENSE`, a class.

    Printed with the payload's own JRE, so the text carried is the one the
    digest-verified artifact actually contains.
    """
    text = subprocess.run(
        [str(layout.java), "-cp", str(jar), "org.bouncycastle.LICENSE"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    target = layout.licenses / f"{jar.stem}-LICENSE.txt"
    target.write_text(text, encoding="utf-8")
    return target.name


def _third_party_text(carried: dict[str, list[str]], declared: dict[str, str]) -> str:
    rows = "\n".join(
        f"| `{jar}` | {declared[jar]} | "
        + ", ".join(f"`{name}`" for name in sorted(set(carried[jar])))
        + " |"
        for jar in sorted(carried)
    )
    return f"""# Third-party components in this bundle

The MS Money decoder is the one dependency here that is not a Python or npm
package, and the bundle also carries a Java runtime. Both are redistributable,
and this is the attribution they require.

## The decoder JARs

Pinned by sha256 in `backend/app/mnymoney/decoder-jars.json`, verified when this
bundle was built, and redistributed under the licences that file records.

| Artifact | Licence | Text |
|---|---|---|
{rows}

Two artifacts ship no licence file of their own and declare Apache-2.0 in their
POM; they are listed against the Apache-2.0 text that travels with them here.
Bouncy Castle's text was printed from `org.bouncycastle.LICENSE` in the
digest-verified JAR itself.

## The Java runtime

A `jlink` image built from the JDK named in `payload.json`. `jlink` copies each
included module's own `legal/` directory into the image, so the runtime's
licences and notices are under `jre/legal/`.

## Python and the Python dependencies

A python-build-standalone CPython distribution, with the dependency set locked
in `backend/uv.lock` — every wheel hash-verified at build time. Each package's
licence travels in its own `*.dist-info/` under `runtime/`.

## Other bundled runtimes

`THIRD-PARTY.txt` lists the licenses, notices, and upstream source for
Codex and Pyodide. The app license is `midinero-LICENSE`.
"""


def write_manifest(layout: Layout, pin: dict, licences: dict[str, list[str]]) -> dict:
    """What this payload is, including the Alembic head it must agree on.

    The head is computed **by the payload's own interpreter, from the payload's
    own revision files**, which is the check that catches the classic bundler
    failure: an app that builds, launches, and then refuses to serve because the
    revisions are not there.
    """
    manifest_environment = child_environment(layout, build_tools=False)
    head = subprocess.run(
        [
            str(layout.python),
            "-c",
            "from app.schema_version import head_revision; print(head_revision())",
        ],
        cwd=layout.backend,
        check=True,
        capture_output=True,
        text=True,
        env=manifest_environment,
    ).stdout.strip()
    manifest = {
        "codex": {"version": pin["codex"]["version"]},
        "python": {
            key: value
            for key, value in pin["python"].items()
            if not key.startswith("//")
        },
        "jre": {
            "feature_version": pin["jre"]["feature_version"],
            "modules": pin["jre"]["modules"],
            "built_from": subprocess.run(
                ["jlink", "--version"], check=True, capture_output=True, text=True
            ).stdout.strip(),
        },
        "alembic_head": head,
        "licenses": {
            jar: sorted(set(files)) for jar, files in sorted(licences.items())
        },
    }
    layout.manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    arguments = parser.parse_args(argv)

    layout = Layout(arguments.output.resolve())
    layout.root.mkdir(parents=True, exist_ok=True)
    pin = load_pin()
    try:
        build_python(layout, pin)
        build_backend(layout)
        build_frontend(layout)
        build_codex(layout, pin)
        build_jre(layout, pin)
        build_decoder(layout)
        build_sandbox(layout)
        licences = collect_licences(layout)
        manifest = write_manifest(layout, pin, licences)
    except (subprocess.CalledProcessError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"payload ready at {layout.root} (schema head {manifest['alembic_head']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
