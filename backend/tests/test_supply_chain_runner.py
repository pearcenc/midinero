"""Checksum and failure propagation contracts for the shared gate (#0361)."""

import hashlib
import io
import json
import re
import tomllib
from datetime import date
from pathlib import Path

import check_supply_chain as gate
import pytest
from pytest import MonkeyPatch


@pytest.mark.parametrize("system", ["Darwin", "Linux"])
@pytest.mark.parametrize("machine", ["x86_64", "arm64"])
def test_host_pins(system: str, machine: str) -> None:
    url, digest = gate.scanner_asset(json.loads(gate.PIN.read_text()), system, machine)
    assert url.startswith("https://github.com/google/osv-scanner/releases/download/")
    assert len(digest) == 64


def test_unsupported_host() -> None:
    with pytest.raises(ValueError, match="No pinned"):
        gate.scanner_asset(json.loads(gate.PIN.read_text()), "Windows", "AMD64")


def test_tampering_refused(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    digest = hashlib.sha256(b"verified").hexdigest()
    pin = {
        "version": "2.5.0",
        "published_at": "2026-01-01",
        "sha256": {"linux_arm64": digest},
    }
    monkeypatch.setattr(gate.platform, "system", lambda: "Linux")
    monkeypatch.setattr(gate.platform, "machine", lambda: "arm64")
    target = tmp_path / f"osv-scanner-2.5.0-{digest}"
    target.write_bytes(b"tampered")
    monkeypatch.setattr(
        gate.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(b"wrong")
    )
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        gate.verified_scanner(pin, tmp_path)
    assert list(tmp_path.iterdir()) == [target]
    monkeypatch.setattr(
        gate.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(b"verified")
    )
    assert gate.verified_scanner(pin, tmp_path).read_bytes() == b"verified"


def test_failures_do_not_skip_later_gates(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[gate.Gate] = []

    def fail(item: gate.Gate) -> bool:
        seen.append(item)
        return False

    monkeypatch.setattr(gate, "run_gate", fail)
    monkeypatch.setattr(gate, "verified_scanner", lambda *args: tmp_path / "scanner")
    assert gate.main() == 1
    assert len(seen) == len(gate.project_gates(gate.ROOT)) + 1
    assert seen[-1].command[-len(gate.LOCKFILES) :] == gate.LOCKFILES
    assert seen[-1].command[2:4] == ("--config", str(gate.OSV_CONFIG))


def test_every_osv_ignore_is_reasoned_and_expires() -> None:
    # An ignore without an expiry would silence an advisory forever (#0434).
    entries = tomllib.loads(gate.OSV_CONFIG.read_text()).get("IgnoredVulns", [])
    for entry in entries:
        assert re.fullmatch(r"GHSA-[0-9a-z]{4}-[0-9a-z]{4}-[0-9a-z]{4}", entry["id"])
        assert isinstance(entry["ignoreUntil"], date)
        assert entry["reason"].strip()
