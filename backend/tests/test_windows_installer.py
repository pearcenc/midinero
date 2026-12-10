"""Validate installer inputs and fail-closed compiler verification (#0352)."""

import hashlib
import json
from pathlib import Path

import build_windows_installer as installer
import pytest


def bundle(tmp_path: Path) -> Path:
    for name in (
        "midinero.exe",
        "resources/app.asar",
        "resources/runtime/python.exe",
        "resources/jre/bin/java.exe",
    ):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"synthetic")
    (tmp_path / "bundle.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "platform": "win32",
                "arch": "x64",
                "app_version": "0.1.0",
            }
        )
    )
    (tmp_path / "resources/payload.json").write_text('{"alembic_head":"synthetic"}')
    return tmp_path


def test_bundle_version_requires_windows_runtime_and_plain_version(tmp_path):
    built = bundle(tmp_path)
    assert installer.bundle_version(built) == "0.1.0"
    manifest = built / "bundle.json"
    original = json.loads(manifest.read_text())
    for changes in (
        {"platform": "darwin"},
        {"arch": "arm64"},
        {"schema_version": 2},
        {"app_version": "0.1.0\nInjected=1"},
    ):
        manifest.write_text(json.dumps(original | changes))
        with pytest.raises(ValueError):
            installer.bundle_version(built)
    manifest.write_text(json.dumps(original))
    (built / "resources/runtime/python.exe").unlink()
    with pytest.raises(ValueError, match="Windows payload"):
        installer.bundle_version(built)
    (built / "resources/app.asar").unlink()
    with pytest.raises(ValueError, match="Missing bundle"):
        installer.bundle_version(built)


def test_compiler_digest_is_verified_before_bytes_can_be_run(tmp_path):
    source = tmp_path / "source.exe"
    source.write_bytes(b"synthetic compiler bytes")
    target = tmp_path / "download.exe"
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    installer.checked_download(source.as_uri(), digest, target)
    assert target.read_bytes() == source.read_bytes()
    with pytest.raises(ValueError, match="mismatch"):
        installer.checked_download(source.as_uri(), "0" * 64, target)
    assert not target.exists()
    with pytest.raises(ValueError, match="pinned"):
        installer.checked_download(source.as_uri(), "not-a-digest", target)
    assert not target.exists()
