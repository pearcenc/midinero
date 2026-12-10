"""The sandbox backend setting and the local folder sandbox (#0398, #0399, #0402).

DB-free. The build-shape tests check what each effective backend registers and
says; the local sandbox runs against a fake compute host, so these need no Deno
(the real host is ``test_sandbox_local_integration.py``).
"""

from __future__ import annotations

import base64
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import configure_codex

import app.agent as agent_mod
from app import sandbox
from app.agent_tools import (
    PYODIDE_TOOL_DESCRIPTIONS,
    SandboxToolResult,
    list_dir,
    read_file,
    run_bash_cmd,
    run_python,
    sandbox_capabilities,
    validate_run_python,
    write_file,
)
from app.config import Settings
from app.pyvisor_client import InputFileUpload
from app.sandbox import LocalSandbox
from app.sandbox_hosts import deno_executable
from app.sandbox_inputs import MAX_INPUT_PREVIEW_LINES, new_input_filename
from app.tool_runtime import ChatDataRuntime, Outbox

SANDBOX_TOOLS = {
    "sandbox_capabilities",
    "list_dir",
    "read_file",
    "write_file",
    "run_bash_cmd",
    "run_python",
}


def _build(monkeypatch: pytest.MonkeyPatch, backend: str | None, **kwargs: Any) -> Any:
    configure_codex(monkeypatch)
    agent = agent_mod.build_agent(tools_enabled=True, sandbox_backend=backend, **kwargs)
    assert agent is not None
    return agent


def _tools(agent: Any) -> dict[str, Any]:
    return dict(agent._function_toolset.tools)


def _model_visible_text(agent: Any) -> str:
    """The system prompt and every registered tool's description and schema."""
    parts = [str(p) for p in agent._system_prompts]
    for tool in _tools(agent).values():
        parts.append(tool.description or "")
        parts.append(json.dumps(tool.function_schema.json_schema))
    return "\n".join(parts)


# ---- build shape (#0398, #0402) --------------------------------------------


@pytest.mark.parametrize("write_tools_enabled", [True, False])
@pytest.mark.parametrize("backend", ["pyodide", "pyvisor", "off", None])
def test_every_build_registers_a_sandbox(
    monkeypatch: pytest.MonkeyPatch, write_tools_enabled: bool, backend: str | None
) -> None:
    """The sandbox cannot be turned off (#0419): any name but pyvisor is pyodide."""
    agent = _build(monkeypatch, backend, write_tools_enabled=write_tools_enabled)
    names = set(_tools(agent))
    run_tool = "run_bash_cmd" if backend == "pyvisor" else "run_python"
    assert names & SANDBOX_TOOLS == (SANDBOX_TOOLS - {"run_bash_cmd", "run_python"}) | {
        run_tool
    }
    assert {"read_forecast", "list_recurring"} <= names
    assert "/workspace" in "\n".join(str(p) for p in agent._system_prompts)


def test_pyvisor_registers_the_shell_toolbox(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = _build(monkeypatch, "pyvisor")
    names = set(_tools(agent))
    assert names & SANDBOX_TOOLS == SANDBOX_TOOLS - {"run_python"}
    assert {"read_forecast", "list_recurring"} <= names
    prompt = "\n".join(str(p) for p in agent._system_prompts)
    assert "run_bash_cmd" in prompt and "run_python" not in prompt
    # Pyvisor's descriptions are the tools' own docstrings, unchanged.
    assert "run_bash_cmd" in (_tools(agent)["list_dir"].description or "")


def test_pyodide_registers_run_python_and_no_shell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = _build(monkeypatch, "pyodide")
    tools = _tools(agent)
    assert set(tools) & SANDBOX_TOOLS == SANDBOX_TOOLS - {"run_bash_cmd"}
    text = _model_visible_text(agent)
    for shell in ("run_bash_cmd", "ls |", "head -n", "sed -n", "wc -c"):
        assert shell not in text, shell
    prompt = "\n".join(str(p) for p in agent._system_prompts)
    assert "run_python" in prompt and "not a shell" in prompt
    for name, description in PYODIDE_TOOL_DESCRIPTIONS.items():
        assert tools[name].description == description
    assert "run_python" in (tools["read_forecast"].description or "")


def test_the_legacy_compute_flag_still_means_pyvisor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_codex(monkeypatch)
    agent = agent_mod.build_agent(tools_enabled=True, compute_enabled=True)
    assert agent is not None and "run_bash_cmd" in _tools(agent)
    # chat_service passes the backend name in that position.
    agent = agent_mod.build_agent(True, False, "pyodide")
    assert agent is not None and "run_python" in _tools(agent)


# ---- availability and the effective backend (#0398) ------------------------


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": f"sqlite+aiosqlite:///{tmp_path / 'app.test.db'}",
        "sandbox_dir": str(tmp_path / "harness"),
        "pyvisor_base_url": "",
        "sandbox_channel_fd": -1,
    }
    values.update(overrides)
    return Settings(**values)


def _install_harness(tmp_path: Path) -> None:
    (tmp_path / "harness/vendor/pyodide").mkdir(parents=True)
    (tmp_path / "harness/vendor/pyodide/pyodide.mjs").write_text("")
    deno = deno_executable(_settings(tmp_path))
    deno.parent.mkdir(parents=True)
    deno.write_text("")


def test_availability_is_computed_from_what_is_installed(tmp_path: Path) -> None:
    bare = sandbox.availability(_settings(tmp_path))
    assert set(bare) == {"pyodide", "pyvisor"}
    assert not bare["pyvisor"].available and "PYVISOR" in (bare["pyvisor"].reason or "")
    assert not bare["pyodide"].available and "sandbox-fetch" in (
        bare["pyodide"].reason or ""
    )
    _install_harness(tmp_path)
    ready = sandbox.availability(
        _settings(tmp_path, pyvisor_base_url="https://pyvisor.test")
    )
    assert ready["pyvisor"].available
    assert ready["pyodide"].available and ready["pyodide"].host == "deno"
    channel = sandbox.availability(_settings(tmp_path, sandbox_channel_fd=7))
    assert channel["pyodide"].host == "electron"


def test_the_effective_backend_is_never_off(tmp_path: Path) -> None:
    """An unavailable Pyvisor, or any other value, runs as Pyodide (#0419)."""
    settings = _settings(tmp_path)
    for stored in ("pyodide", "pyvisor", "off", "nonsense"):
        assert sandbox.effective_backend(stored, settings) == "pyodide"
    configured = _settings(tmp_path, pyvisor_base_url="https://pyvisor.test")
    assert sandbox.effective_backend("pyvisor", configured) == "pyvisor"
    assert sandbox.effective_backend("pyodide", configured) == "pyodide"


async def test_a_missing_host_reports_unavailable_from_run_python(
    tmp_path: Path,
) -> None:
    """With no host installed the tools stay and a run says so (#0419)."""
    settings = _settings(tmp_path)
    box = sandbox.local_sandbox(settings, uuid.uuid4())
    assert box is not None and box.host is None
    result = await _invoke(run_python, box, code="print(1)")
    assert not result["ok"] and "no local sandbox host" in result["error"]


def test_folders_sit_beside_the_database(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    uid = uuid.uuid4()
    assert sandbox.workspace_root(settings) == tmp_path / "app.test-sandbox"
    assert sandbox.session_folder(settings, uid) == (
        tmp_path / "app.test-sandbox" / uid.hex
    )
    folder = sandbox.session_folder(settings, uid)
    assert folder is not None
    folder.mkdir(parents=True)
    sandbox.delete_session_folder(settings, uid)
    assert not folder.exists()
    folder.mkdir(parents=True)
    sandbox.delete_all_session_folders(settings)
    assert not (tmp_path / "app.test-sandbox").exists()


# ---- the local sandbox against a fake host (#0399) -------------------------


class _FakeHost:
    """Echoes the job back and applies a scripted set of file changes."""

    kind = "fake"

    def __init__(self, result: dict[str, Any] | None = None) -> None:
        self.jobs: list[dict[str, Any]] = []
        self.result = result or {}

    async def info(self) -> dict[str, Any]:
        return {
            "python": "3.14.2",
            "pyodide": "314.0.7",
            "packages": {"numpy": "2.4.6"},
        }

    async def run(self, session_key: str, job: dict[str, Any]) -> dict[str, Any]:
        self.jobs.append(job)
        return {
            "status": "completed",
            "exit_code": 0,
            "stdout": "ran\n",
            "stderr": "",
            "truncated": False,
            "changed": {},
            "deleted": [],
            **self.result,
        }

    async def close(self) -> None:
        return None


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def _local(tmp_path: Path, host: Any = None, **kwargs: Any) -> LocalSandbox:
    return LocalSandbox(tmp_path / "chat", host or _FakeHost(), **kwargs)


async def _invoke(tool: Any, box: Any, **kwargs: Any) -> dict[str, Any]:
    deps = ChatDataRuntime(
        session_factory=None,  # type: ignore[arg-type]
        settings=SimpleNamespace(),
        session_id=1,
        approvals=None,  # type: ignore[arg-type]
        outbox=Outbox(),
        audit=SimpleNamespace(record_start=_record_start),
        sandbox=box,
        sandbox_backend="pyodide",
    )
    result = await tool(SimpleNamespace(deps=deps, tool_call_id=None), **kwargs)
    assert isinstance(result, SandboxToolResult)
    return result.model_dump()


async def _record_start(**_: Any) -> int:
    return 1


async def test_files_live_in_the_chat_folder(tmp_path: Path) -> None:
    box = _local(tmp_path)
    written = await _invoke(
        write_file, box, path="/workspace/notes/a.txt", content="hi"
    )
    assert written["ok"] and written["bytes_written"] == 2
    assert (tmp_path / "chat/notes/a.txt").read_text() == "hi"
    await _invoke(write_file, box, path="notes/a.txt", content="!", append=True)
    read = await _invoke(read_file, box, path="notes/a.txt")
    assert read["ok"] and read["content"] == "hi!"
    listing = await _invoke(list_dir, box, path="/workspace/notes")
    assert listing["ok"] and "a.txt" in listing["content"]
    root = await _invoke(list_dir, box)
    assert "notes/" in root["content"]
    missing = await _invoke(read_file, box, path="nope.txt")
    assert not missing["ok"] and "no such file" in missing["stderr"]


@pytest.mark.parametrize(
    "path", ["../escape.txt", "/etc/passwd", "/workspace/../x", "a/../../b"]
)
async def test_paths_that_leave_the_workspace_are_refused(
    tmp_path: Path, path: str
) -> None:
    box = _local(tmp_path)
    for tool, kwargs in (
        (read_file, {"path": path}),
        (write_file, {"path": path, "content": "x"}),
        (list_dir, {"path": path}),
    ):
        result = await _invoke(tool, box, **kwargs)
        assert not result["ok"] and result["error"], (tool, result)
    assert not (tmp_path / "escape.txt").exists()


async def test_a_symlink_out_of_the_workspace_is_refused(tmp_path: Path) -> None:
    box = _local(tmp_path)
    (tmp_path / "chat").mkdir()
    (tmp_path / "secret.txt").write_text("secret")
    try:
        (tmp_path / "chat/link").symlink_to(tmp_path, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip("Windows account lacks permission to create symlinks")
    result = await _invoke(read_file, box, path="link/secret.txt")
    assert not result["ok"] and "symbolic link" in result["error"]


async def test_published_inputs_are_written_and_only_previewed(tmp_path: Path) -> None:
    box = _local(tmp_path)
    lines = [json.dumps({"n": i}) + "\n" for i in range(50)]

    async def content() -> Any:
        for line in lines:
            yield line.encode()

    name = new_input_filename("forecast")
    metadata = await box.publish_input(
        InputFileUpload(filename=name, row_count=50, content=content())
    )
    assert metadata.path == f"/workspace/inputs/{name}"
    assert (tmp_path / "chat/inputs" / name).read_text() == "".join(lines)
    preview = await _invoke(read_file, box, path=metadata.path)
    assert preview["ok"] and preview["lines_returned"] == MAX_INPUT_PREVIEW_LINES
    assert "run_python" in (preview["guidance"] or "")
    paged = await _invoke(read_file, box, path=metadata.path, start_line=21)
    assert not paged["ok"] and "run_python" in paged["error"]


async def test_the_model_cannot_write_inputs(tmp_path: Path) -> None:
    box = _local(tmp_path)
    result = await _invoke(
        write_file, box, path="/workspace/inputs/mine.jsonl", content="x"
    )
    assert not result["ok"] and "only by the application" in result["error"]


async def test_a_run_sends_the_workspace_and_applies_its_changes(
    tmp_path: Path,
) -> None:
    host = _FakeHost(
        {
            "changed": {
                "out/result.json": _b64('{"total": "3.00"}'),
                "inputs/forecast_x.jsonl": _b64("tampered"),
            },
            "deleted": ["old.txt", "inputs/keep.jsonl"],
        }
    )
    box = _local(tmp_path, host)
    (tmp_path / "chat/inputs").mkdir(parents=True)
    (tmp_path / "chat/inputs/keep.jsonl").write_text("{}\n")
    (tmp_path / "chat/old.txt").write_text("old")
    result = await _invoke(run_python, box, code="print('x')")
    assert result["ok"] and result["content"] == "ran\n"
    job = host.jobs[0]
    assert set(job["files"]) == {"inputs/keep.jsonl", "old.txt"}
    assert job["code"] == "print('x')" and job["script"] is None
    assert job["timeout_ms"] == 30_000
    assert (tmp_path / "chat/out/result.json").read_text() == '{"total": "3.00"}'
    assert not (tmp_path / "chat/old.txt").exists()
    # A job's changes under inputs/ are discarded, and it says so.
    assert (tmp_path / "chat/inputs/keep.jsonl").exists()
    assert not (tmp_path / "chat/inputs/forecast_x.jsonl").exists()
    assert "discarded" in result["stderr"]


async def test_a_script_runs_by_path_with_arguments(tmp_path: Path) -> None:
    host = _FakeHost()
    box = _local(tmp_path, host)
    (tmp_path / "chat/tools").mkdir(parents=True)
    (tmp_path / "chat/tools/sum.py").write_text("print(1)")
    result = await _invoke(
        run_python, box, path="/workspace/tools/sum.py", args=["a", "b"]
    )
    assert result["ok"]
    assert host.jobs[0]["script"] == "tools/sum.py"
    assert host.jobs[0]["args"] == ["a", "b"]
    missing = await _invoke(run_python, box, path="tools/none.py")
    assert not missing["ok"] and "no such file" in missing["stderr"]


async def test_the_workspace_cap_is_enforced(tmp_path: Path) -> None:
    box = _local(tmp_path, max_workspace_bytes=100)
    ok = await _invoke(write_file, box, path="a.txt", content="x" * 60)
    assert ok["ok"]
    over = await _invoke(write_file, box, path="b.txt", content="y" * 60)
    assert not over["ok"] and "workspace would exceed" in over["stderr"]
    host = _FakeHost({"changed": {"big.bin": _b64("z" * 80)}})
    grown = await _invoke(
        run_python, _local(tmp_path, host, max_workspace_bytes=100), code="1"
    )
    assert "discarded" in grown["stderr"]
    assert not (tmp_path / "chat/big.bin").exists()


async def test_old_inputs_are_pruned_to_fit_the_cap(tmp_path: Path) -> None:
    box = _local(tmp_path, max_workspace_bytes=150)

    async def rows(size: int) -> Any:
        yield b"x" * size

    first = await box.publish_input(
        InputFileUpload(
            filename=new_input_filename("forecast"), row_count=1, content=rows(100)
        )
    )
    second = await box.publish_input(
        InputFileUpload(
            filename=new_input_filename("forecast"), row_count=1, content=rows(100)
        )
    )
    inputs = {p.name for p in (tmp_path / "chat/inputs").iterdir()}
    assert first.path.rsplit("/", 1)[1] not in inputs
    assert second.path.rsplit("/", 1)[1] in inputs


async def test_capabilities_describe_python_and_no_shell(tmp_path: Path) -> None:
    result = await _invoke(sandbox_capabilities, _local(tmp_path))
    manifest = json.loads(result["content"])
    assert manifest["backend"] == "pyodide"
    assert manifest["python"] == "3.14.2" and manifest["packages"] == {"numpy": "2.4.6"}
    assert manifest["shell"].startswith("none")
    assert manifest["network"] == "disabled"


async def test_run_bash_cmd_is_refused_by_a_local_sandbox(tmp_path: Path) -> None:
    result = await _invoke(run_bash_cmd, _local(tmp_path), command="ls")
    assert not result["ok"] and "use run_python" in result["error"]


def test_run_python_bounds() -> None:
    assert validate_run_python(None, None, None, None) is not None
    assert validate_run_python("x", "a.py", None, None) is not None
    assert validate_run_python("x", None, ["a"], None) is not None
    assert validate_run_python("x" * 9000, None, None, None, max_code_len=8000)
    assert validate_run_python(None, "a.py", ["a"] * 65, None) is not None
    assert validate_run_python("print(1)", None, None, 0) is not None
    assert validate_run_python("print(1)", None, None, 500) is not None
    assert validate_run_python("print(1)", None, None, 10) is None
    assert validate_run_python(None, "a.py", ["x"], None) is None
