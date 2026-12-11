"""The runtime payload, from the repository's side (story #0313).

Building one takes a JDK, a network and about two minutes, so `make payload` and
`make payload-check` own that. What belongs here is everything that can be wrong
*before* a build: a pin that has drifted from the interpreter this repository
declares, a layout that no longer matches the shape `desktop/src/backend.js`
resolves, a decoder lockfile that pins bytes it cannot attribute.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _load(name: str):
    """Import a `scripts/` module by path; `scripts/` is not a package."""
    spec = importlib.util.spec_from_file_location(
        name, _REPO_ROOT / "scripts" / f"{name}.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


build_payload = _load("build_payload")
check_payload = _load("check_payload")


def test_the_pinned_interpreter_is_the_one_this_repository_declares() -> None:
    """A bundle that ships a different Python than the suite runs is a bundle
    whose failures nothing here can reproduce."""
    pin = build_payload.load_pin()
    declared = (_REPO_ROOT / "backend" / ".python-version").read_text("utf-8").strip()
    assert pin["python"]["version"].startswith(declared)
    assert build_payload.python_request(pin) == f"cpython-{pin['python']['version']}"


@pytest.mark.parametrize(
    ("system", "suffix"),
    [
        ("linux", "linux-x86_64-gnu"),
        ("linux", "linux-aarch64-musl"),
        ("darwin", "macos-aarch64-none"),
        ("win32", "windows-x86_64-none"),
    ],
)
def test_python_payload_uses_uvs_resolved_distribution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, system: str, suffix: str
) -> None:
    pin = build_payload.load_pin()
    layout = build_payload.Layout(tmp_path, platform=system)
    install_dir = tmp_path / ".python-install"
    tree = install_dir / f"{build_payload.python_request(pin)}-{suffix}"
    interpreter = tree / ("python.exe" if system == "win32" else "bin/python3")

    def run(command, **kwargs):
        if command[:3] == ["uv", "python", "install"]:
            interpreter.parent.mkdir(parents=True)
            interpreter.write_text("synthetic interpreter")
        if command[:3] == ["uv", "python", "find"]:
            assert kwargs["env"]["UV_PYTHON_INSTALL_DIR"] == str(install_dir)
            assert "--managed-python" in command and "--no-python-downloads" in command
            assert command[-1] == build_payload.python_request(pin)
            return subprocess.CompletedProcess(command, 0, str(interpreter) + "\n")
        return subprocess.CompletedProcess(command, 0, "")

    monkeypatch.setattr(build_payload, "_run", run)
    build_payload.build_python(layout, pin)
    assert layout.python.read_text() == "synthetic interpreter"
    assert not install_dir.exists()


def test_python_payload_refuses_an_interpreter_outside_its_install_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "checkout" / "bin" / "python3"
    outside.parent.mkdir(parents=True)
    outside.write_text("unrelated interpreter")
    monkeypatch.setattr(
        build_payload,
        "_run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 0, str(outside)),
    )
    with pytest.raises(RuntimeError, match="outside the payload install directory"):
        build_payload.build_python(
            build_payload.Layout(tmp_path / "payload", platform="linux"),
            build_payload.load_pin(),
        )
    assert outside.read_text() == "unrelated interpreter"


def test_the_layout_is_the_shape_the_shell_resolves() -> None:
    """`desktop/src/backend.js` computes these paths for a packaged launch, and
    this script creates them. They are two halves of one contract."""
    layout = build_payload.Layout(Path("/bundle"), platform="darwin")
    assert layout.python == Path("/bundle") / "runtime" / "bin" / "python3"
    assert layout.java == Path("/bundle") / "jre" / "bin" / "java"
    assert layout.backend == Path("/bundle/backend")
    assert layout.frontend == Path("/bundle/frontend")
    assert layout.decoder == Path("/bundle/decoder")
    assert layout.codex == Path("/bundle/codex/codex")

    windows = build_payload.Layout(Path("/bundle"), platform="win32")
    assert windows.python == Path("/bundle") / "runtime" / "python.exe"
    assert windows.java == Path("/bundle") / "jre" / "bin" / "java.exe"
    assert windows.codex == Path("/bundle/codex/codex.exe")

    shell = (_REPO_ROOT / "desktop" / "src" / "backend.js").read_text("utf-8")
    for segments in [
        "['bin', 'python3']",
        "['Scripts', 'python.exe']",
        "'runtime'",
        "'jre', 'bin'",
        "'java.exe'",
        "'backend'",
        "'frontend'",
        "'decoder'",
        "'codex'",
    ]:
        assert segments in shell


def test_windows_payload_checks_use_the_bundled_python_and_system_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    windows = tmp_path / "Windows"
    monkeypatch.setenv("SystemRoot", str(windows))
    monkeypatch.setenv("PATH", str(tmp_path / "developer-tools"))
    monkeypatch.setattr(
        check_payload,
        "Layout",
        lambda root: build_payload.Layout(root, platform="win32"),
    )

    assert check_payload._python(tmp_path) == tmp_path / "runtime" / "python.exe"
    environment = check_payload._payload_env(tmp_path)
    assert environment["PATH"] == str(windows / "System32")
    assert environment["SystemRoot"] == str(windows)


def test_runtime_notices_cover_the_pinned_components(tmp_path: Path) -> None:
    notice_root = _REPO_ROOT / "licenses"
    index = (notice_root / "THIRD-PARTY.txt").read_text(encoding="utf-8")
    sandbox = json.loads((_REPO_ROOT / "sandbox/manifest.json").read_text("utf-8"))

    assert f"tree/rust-v{build_payload.load_pin()['codex']['version']}" in index
    assert f"pyodide/tree/{sandbox['pyodide']['version']}" in index
    assert f"cpython/tree/v{sandbox['pyodide']['python']}" in index
    assert f"deno/tree/v{sandbox['deno']['version']}" in index
    assert (notice_root / "deno/LICENSE").stat().st_size > 0

    build_payload.copy_runtime_notices(tmp_path)

    assert (tmp_path / "midinero-LICENSE").read_bytes() == (
        _REPO_ROOT / "LICENSE"
    ).read_bytes()
    assert (tmp_path / "THIRD-PARTY.txt").read_text(encoding="utf-8") == index
    for component, expected in (
        ("codex", ("LICENSE", "NOTICE", "Ratatui-LICENSE")),
        ("pyodide", ("LICENSE", "CPython-LICENSE")),
    ):
        for name in expected:
            source = notice_root / component / name
            assert source.stat().st_size > 0
            assert (tmp_path / component / name).read_bytes() == source.read_bytes()


def test_codex_release_is_pinned_for_desktop_platforms() -> None:
    pin = build_payload.load_pin()
    assert pin["codex"]["version"] == "0.174.0"
    for system, machine in (
        ("darwin", "arm64"),
        ("darwin", "x86_64"),
        ("win32", "AMD64"),
        ("win32", "ARM64"),
    ):
        asset = build_payload.codex_asset(pin, system, machine)
        assert asset["file"].startswith("codex-")
        assert len(asset["sha256"]) == 64

    dockerfile = (_REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert f"ARG CODEX_VERSION={pin['codex']['version']}\n" in dockerfile
    for platform in ("linux-aarch64", "linux-x86_64"):
        assert (
            f"--checksum=sha256:{pin['codex']['assets'][platform]['sha256']}"
            in dockerfile
        )


def test_codex_payload_accepts_only_the_verified_expected_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = "codex-x86_64-apple-darwin"
    binary = b"synthetic-cli"
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        info = tarfile.TarInfo(member)
        info.size = len(binary)
        archive.addfile(info, io.BytesIO(binary))
    archive_bytes = output.getvalue()
    pin = {
        "codex": {
            "version": "0.174.0",
            "assets": {
                "macos-x86_64": {
                    "file": member + ".tar.gz",
                    "sha256": hashlib.sha256(archive_bytes).hexdigest(),
                }
            },
        }
    }
    monkeypatch.setattr(build_payload.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(
        build_payload.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: io.BytesIO(archive_bytes),
    )
    layout = build_payload.Layout(tmp_path, platform="darwin")
    build_payload.build_codex(layout, pin)
    assert layout.codex.read_bytes() == binary
    pin["codex"]["assets"]["macos-x86_64"]["sha256"] = "0" * 64
    with pytest.raises(RuntimeError, match="checksum mismatch"):
        build_payload.build_codex(layout, pin)


def test_the_jre_is_the_modules_the_decoder_needs_and_no_more() -> None:
    """`jlink` is the difference between ~300 MB and ~50 MB, and between a JRE
    that is somebody's and one that is a pinned set of bytes."""
    pin = build_payload.load_pin()
    arguments = build_payload.jlink_arguments(pin, Path("/out/jre"))
    assert arguments[:3] == ["jlink", "--add-modules", ",".join(pin["jre"]["modules"])]
    assert "java.base" in pin["jre"]["modules"]
    # A module set that grew without anyone noticing is the thing this catches.
    assert set(pin["jre"]["modules"]) == {
        "java.base",
        "java.desktop",
        "java.naming",
        "java.scripting",
        "java.sql",
    }
    assert arguments[-2:] == ["--output", str(Path("/out/jre"))]
    assert "--strip-debug" in arguments


@pytest.mark.parametrize(
    ("output", "expected"),
    [("21.0.11", 21), ("21", 21), ('openjdk version "17.0.9"', 17)],
)
def test_the_jdk_major_version_is_read_from_what_the_tool_prints(
    output: str, expected: int
) -> None:
    assert build_payload.feature_version(output) == expected


def test_a_version_that_is_not_one_is_refused() -> None:
    """Rather than defaulted: building against the wrong JDK produces an image
    that runs and then fails on a class file version nobody was looking for."""
    with pytest.raises(ValueError, match="no version"):
        build_payload.feature_version("not a version")


def test_every_pinned_jar_records_what_carrying_it_requires() -> None:
    """The bundle redistributes these, so the file that pins the bytes pins the
    licence too — and the build refuses a payload it cannot attribute."""
    lock = json.loads(
        (_REPO_ROOT / "backend" / "app" / "mnymoney" / "decoder-jars.json").read_text(
            "utf-8"
        )
    )
    assert lock["jars"], "the decoder lockfile is empty"
    for jar in lock["jars"]:
        assert jar["license"] in {"Apache-2.0", "MIT"}, jar["file"]
        assert len(jar["sha256"]) == 64
