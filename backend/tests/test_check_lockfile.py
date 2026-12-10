"""Unit tests for scripts/check_lockfile.py's pure hash-checking logic (AC.1)."""

from __future__ import annotations

import check_lockfile as cl


def _registry(name: str, *, hashes: list[str] | None = None) -> dict[str, object]:
    entry: dict[str, object] = {
        "name": name,
        "version": "1.0.0",
        "source": {"registry": "https://pypi.org/simple"},
    }
    if hashes is not None:
        entry["wheels"] = [{"hash": h} for h in hashes]
    return entry


def test_all_registry_packages_have_hashes() -> None:
    data = {
        "package": [
            _registry("foo", hashes=["sha256:abc"]),
            _registry("bar", hashes=["sha256:def"]),
        ]
    }
    assert cl.find_missing_hashes(data) == []


def test_sdist_hashes_count_too() -> None:
    entry = _registry("foo")  # no wheels hash set
    entry["sdist"] = {"hash": "sha256:abc"}
    assert cl.find_missing_hashes({"package": [entry]}) == []


def test_registry_package_without_hashes_is_reported() -> None:
    data = {"package": [_registry("foo")]}  # registry but no sdist/wheels hash
    assert cl.find_missing_hashes(data) == ["foo"]


def test_non_sha256_hashes_are_reported() -> None:
    data = {"package": [_registry("foo", hashes=["md5:zzz"])]}
    assert cl.find_missing_hashes(data) == ["foo"]


def test_project_entry_without_registry_source_is_not_hash_gated() -> None:
    data = {
        "package": [{"name": "backend", "version": "0.1.0", "source": {"virtual": "."}}]
    }
    assert cl.find_missing_hashes(data) == []


def test_missing_or_malformed_package_section() -> None:
    assert cl.find_missing_hashes({}) == []
    assert cl.find_missing_hashes({"package": "nope"}) == []
