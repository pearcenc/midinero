"""Opt-in hook setup preserves existing Git configuration (#0361)."""

import subprocess
from pathlib import Path

import install_hooks
import pytest
from pytest import MonkeyPatch


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: MonkeyPatch) -> Path:
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global-config"))
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    root = tmp_path / "repo"
    subprocess.run(["git", "init", "--quiet", str(root)], check=True)
    return root


def test_install_is_local_and_repeatable(repository: Path) -> None:
    install_hooks.install(repository)
    install_hooks.install(repository)
    value = subprocess.check_output(
        ["git", "config", "--local", "--get", "core.hooksPath"],
        cwd=repository,
        text=True,
    )
    assert value.strip() == ".githooks"


@pytest.mark.parametrize("scope", ["--local", "--global"])
def test_preserves_configured_path(repository: Path, scope: str) -> None:
    subprocess.run(
        ["git", "config", scope, "core.hooksPath", "custom-hooks"],
        cwd=repository,
        check=True,
    )
    with pytest.raises(ValueError, match="existing core.hooksPath"):
        install_hooks.install(repository)
    assert (
        subprocess.check_output(
            ["git", "config", "--get", "core.hooksPath"], cwd=repository, text=True
        ).strip()
        == "custom-hooks"
    )


@pytest.mark.parametrize("symlink", [False, True])
def test_preserves_existing_hook(repository: Path, symlink: bool) -> None:
    hook = repository / ".git/hooks/pre-push"
    if symlink:
        try:
            hook.symlink_to("missing-hook-target")
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            pytest.skip("Windows account lacks permission to create symlinks")
    else:
        hook.write_text("existing hook")
    with pytest.raises(ValueError, match="existing pre-push"):
        install_hooks.install(repository)
    assert hook.is_symlink() if symlink else hook.read_text() == "existing hook"
    assert (
        subprocess.run(
            ["git", "config", "--local", "--get", "core.hooksPath"], cwd=repository
        ).returncode
        == 1
    )
