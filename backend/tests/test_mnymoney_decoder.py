"""The pinned, offline-buildable MS Money decoder (story #0213).

These run without a JVM and without a network: what is under test is the
lockfile contract — that every artifact is pinned, that a JAR whose bytes do not
match its digest is refused and removed rather than used, and that a decoder
already present needs neither a download nor ``javac``.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

import pytest

from app import appdir
from app.mnymoney import config, export

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


# ---- the lockfile ----------------------------------------------------------


def test_every_decoder_artifact_is_pinned_by_digest() -> None:
    """The decoder was the one dependency whose bytes were never verified."""
    assert config.JARS, "the decoder lockfile is empty"
    for jar in config.JARS:
        assert _SHA256.match(jar.sha256), jar.file
        assert jar.file.endswith(".jar")
        assert not jar.path.startswith("/")
    assert len({jar.file for jar in config.JARS}) == len(config.JARS)


def test_the_repository_is_pinned_to_maven_central_over_https() -> None:
    assert config.MAVEN.startswith("https://")


def test_the_classpath_is_the_compiled_dumper_plus_every_pinned_jar() -> None:
    entries = config.classpath().split(os.pathsep)
    assert entries[0].endswith("classes")
    assert entries[1:] == [str(config.VENDOR / jar.file) for jar in config.JARS]


# ---- verification ----------------------------------------------------------


def _lock_one(monkeypatch: pytest.MonkeyPatch, vendor: Path, sha256: str) -> config.Jar:
    jar = config.Jar(
        path="org/example/thing/1.0",
        file="thing-1.0.jar",
        sha256=sha256,
        license="Apache-2.0",
    )
    monkeypatch.setattr(config, "VENDOR", vendor)
    monkeypatch.setattr(config, "JARS", [jar])
    return jar


def test_a_present_jar_that_matches_is_accepted_without_a_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    payload = b"decoder bytes"
    digest = hashlib.sha256(payload).hexdigest()
    jar = _lock_one(monkeypatch, tmp_path, digest)
    (tmp_path / jar.file).write_bytes(payload)

    def never(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a verified jar must not be downloaded again")

    monkeypatch.setattr(export.urllib.request, "urlretrieve", never)
    export.fetch_jars(quiet=True)


def test_a_jar_that_does_not_match_its_digest_is_refused_and_removed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This code hands the file password to what these archives contain."""
    jar = _lock_one(monkeypatch, tmp_path, "0" * 64)
    present = tmp_path / jar.file
    present.write_bytes(b"not what was pinned")
    with pytest.raises(export.DecoderError) as exc:
        export.fetch_jars(quiet=True)
    assert jar.file in str(exc.value)
    assert "0" * 64 in str(exc.value)
    assert not present.exists(), "a rejected jar must not be left to be reused"


def test_a_download_failure_is_a_decoder_error_not_a_bad_password(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    jar = _lock_one(monkeypatch, tmp_path, "0" * 64)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("no route to host")

    monkeypatch.setattr(export.urllib.request, "urlretrieve", fail)
    with pytest.raises(export.DecoderError, match="could not download"):
        export.fetch_jars(quiet=True)
    assert not (tmp_path / jar.file).exists()
    assert not (tmp_path / jar.file).with_suffix(".part").exists()


# ---- what the runtime image must not need ----------------------------------


def test_a_prebuilt_decoder_needs_neither_the_network_nor_javac(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The container case: everything baked in at image build time."""
    vendor = tmp_path / "vendor"
    vendor.mkdir()
    jar = _lock_one(monkeypatch, vendor, "0" * 64)
    (vendor / jar.file).write_bytes(b"whatever")
    classes = tmp_path / ".build" / "classes"
    classes.mkdir(parents=True)
    (classes / "MnyDump.class").write_bytes(b"\xca\xfe\xba\xbe")
    monkeypatch.setattr(config, "BUILD", tmp_path / ".build")

    def never(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a prebuilt decoder must not reach the network")

    monkeypatch.setattr(export.urllib.request, "urlretrieve", never)
    monkeypatch.setattr(export.shutil, "which", lambda _tool: None)
    assert export.is_built() is True
    export.ensure(quiet=True)  # does nothing, and must not raise


def test_a_missing_class_makes_ensure_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(config, "BUILD", tmp_path / ".build")
    monkeypatch.setattr(config, "VENDOR", tmp_path / "vendor")
    built: list[bool] = []
    monkeypatch.setattr(export, "build", lambda quiet=False: built.append(True))
    assert export.is_built() is False
    export.ensure(quiet=True)
    assert built == [True]


def test_the_decoder_directory_is_relocatable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """So an image or a bundle can put regenerable artifacts somewhere writable.

    Three answers in priority order: the override, the bundle's application
    directory, and `backend/` beside a checkout (#0311).
    """
    monkeypatch.setenv("MIDINERO_DECODER_DIR", str(tmp_path))
    assert config._decoder_root() == tmp_path

    monkeypatch.delenv("MIDINERO_DECODER_DIR")
    monkeypatch.setenv(appdir.APP_DIR_VARIABLE, str(tmp_path / "appdir"))
    assert config._decoder_root() == tmp_path / "appdir" / "decoder"

    monkeypatch.delenv(appdir.APP_DIR_VARIABLE)
    assert config._decoder_root() == config._BACKEND


# ---- the password contract, unchanged --------------------------------------


def test_the_password_comes_from_the_environment_and_nowhere_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MNYPW", "s3cret")
    assert config.password() == "s3cret"
    monkeypatch.delenv("MNYPW")
    with pytest.raises(RuntimeError, match="MNYPW is not set"):
        config.password()
