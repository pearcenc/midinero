"""Where a bundled app keeps its data (story #0311).

`app/config.py` resolved everything from its own file location, which in a
bundle is inside the bundle: not writable, not the user's, and on macOS not
preserved across an upgrade. These tests pin the two modes, the marker that
decides between them, and the first-run timezone — the sharpest edge in the
story, because getting it wrong is silent and makes the agent and the UI
disagree about what day it is.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app import appdir

# ---- the per-user location is the platform's --------------------------------


@pytest.mark.parametrize(
    ("platform", "environment", "tail"),
    [
        ("darwin", {}, ("Library", "Application Support", "midinero")),
        ("linux", {}, (".local", "share", "midinero")),
        ("linux", {"XDG_DATA_HOME": "/xdg"}, Path("/xdg/midinero").parts),
        ("win32", {"LOCALAPPDATA": "C:/Users/x/AppData/Local"}, ("Local", "midinero")),
        ("win32", {}, ("AppData", "Local", "midinero")),
    ],
)
def test_the_platform_directory_is_the_one_the_platform_expects(
    platform: str, environment: dict[str, str], tail: tuple[str, ...]
) -> None:
    """A desktop app that invents its own location is one nobody can find."""
    directory = appdir.platform_directory(platform, environment)
    assert directory.parts[-len(tail) :] == tail


# ---- which mode is in force is not guessed ----------------------------------


def test_the_override_wins_outright() -> None:
    """The desktop launcher sets it; a test sets it to a tmp_path."""
    assert appdir.application_directory(
        {appdir.APP_DIR_VARIABLE: "/somewhere"}
    ) == Path("/somewhere")
    assert appdir.application_directory({appdir.APP_DIR_VARIABLE: "~/x"}) == (
        Path.home() / "x"
    )


def test_a_checkout_is_recognised_by_a_marker_a_bundle_cannot_have(
    tmp_path: Path,
) -> None:
    """Two conditions, and the second is the one that matters for a bundle."""
    assert appdir.is_checkout(tmp_path) is False

    (tmp_path / "Makefile").write_text("all:\n", encoding="utf-8")
    assert appdir.is_checkout(tmp_path) is False  # half a marker is not one

    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "pyproject.toml").write_text(
        "[project]\n", encoding="utf-8"
    )
    assert appdir.is_checkout(tmp_path) is True


@pytest.mark.skipif(
    os.name == "nt", reason="chmod cannot make a directory read-only on Windows"
)
def test_a_read_only_checkout_is_not_a_place_to_put_a_database(
    tmp_path: Path,
) -> None:
    """A copied bundle-like tree falls back rather than failing at first write."""
    (tmp_path / "Makefile").write_text("all:\n", encoding="utf-8")
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "pyproject.toml").write_text(
        "[project]\n", encoding="utf-8"
    )
    tmp_path.chmod(0o500)
    try:
        assert appdir.is_checkout(tmp_path) is False
    finally:
        tmp_path.chmod(0o700)


def test_this_checkout_keeps_its_database_beside_itself() -> None:
    """Development is unchanged by the bundle work, which is the point."""
    assert appdir.is_checkout() is True
    assert appdir.database_path({}).name == "midinero.db"
    assert appdir.decoder_directory({}).name == "backend"


def test_a_bundle_keeps_everything_under_the_application_directory(
    tmp_path: Path,
) -> None:
    environment = {appdir.APP_DIR_VARIABLE: str(tmp_path)}
    assert appdir.database_path(environment) == tmp_path / "midinero.db"
    assert appdir.decoder_directory(environment) == tmp_path / "decoder"


# ---- the first-run timezone -------------------------------------------------


def test_the_zone_comes_from_etc_localtime(tmp_path: Path) -> None:
    zoneinfo = tmp_path / "usr" / "share" / "zoneinfo" / "Europe"
    zoneinfo.mkdir(parents=True)
    (zoneinfo / "London").write_bytes(b"TZif")
    link = tmp_path / "localtime"
    try:
        link.symlink_to(zoneinfo / "London")
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip("Windows account lacks permission to create symlinks")
    assert appdir.system_timezone(link, {}) == "Europe/London"


def test_TZ_is_honoured_before_the_file() -> None:
    assert appdir.system_timezone(environment={"TZ": "Asia/Tokyo"}) == "Asia/Tokyo"


def test_a_zone_that_is_not_a_zone_is_ignored(tmp_path: Path) -> None:
    """Rather than stored: a bad zone in the settings row breaks every date."""
    missing = tmp_path / "nowhere"
    assert appdir.system_timezone(missing, {"TZ": "Not/AZone"}) is None


@pytest.mark.parametrize(
    "content", ["not-a-symlink-target", "outside/zoneinfo/entirely"]
)
def test_an_unreadable_localtime_gives_up_rather_than_guessing(
    tmp_path: Path, content: str
) -> None:
    """`None` keeps the built-in default, which is the honest answer.

    Windows and a container with a *copied* `/etc/localtime` both land here.
    """
    path = tmp_path / content.replace("/", "-")
    path.write_bytes(b"TZif")
    assert appdir.system_timezone(path, {}) is None
    assert appdir.system_timezone(tmp_path / "absent", {}) is None
