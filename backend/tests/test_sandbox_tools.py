"""DB-free unit tests for the Pyvisor sandbox filesystem toolbox (feature #0070).

Exercises the four tools — ``list_dir`` / ``read_file`` / ``write_file`` /
``run_bash_cmd`` — against a fake in-process compute client and a real
``Outbox``/fake audit so no test hits the network, the database, or Pyvisor.
Covers allowlist membership, enablement gating, bounds validation, the
globally-unique session id reuse, and each common-failure path (busy, poll
timeout, not-found, transport error, timed_out / runtime_error / non-zero-exit
outcomes), plus the ``read_file`` truncation clip and the ``write_file`` cap.
"""

from __future__ import annotations

import base64
import inspect
import json
from types import SimpleNamespace

import pytest
from conftest import configure_codex

import app.agent as agent_mod
import app.agent_tools as agent_tools_mod
from app.agent_tools import (
    DATA_TOOL_ALLOWLIST,
    MAX_READ_FILE_LINES,
    SandboxToolResult,
    list_dir,
    read_file,
    register_data_tools,
    run_bash_cmd,
    sandbox_capabilities,
    write_file,
)
from app.pyvisor_client import (
    ComputeResult,
    PyvisorBusyError,
    PyvisorNotFoundError,
    PyvisorPollTimedOutError,
    PyvisorUnavailableError,
)
from app.sandbox_inputs import INPUT_DIRECTORY, MAX_INPUT_PREVIEW_LINES
from app.tool_runtime import ChatDataRuntime, Outbox

# A fixed, realistic globally-unique Pyvisor session id (``chat-<uid-hex>``).
PYVISOR_SESSION_ID = "chat-0123456789abcdef0123456789abcdef"


class _FakeAudit:
    """Minimal audit seam: record starts, never persist (DB-free here)."""

    def __init__(self) -> None:
        self.starts: list[dict] = []

    async def record_start(self, **kwargs: object) -> int:
        self.starts.append(dict(kwargs))
        return len(self.starts)

    async def record_decision(self, *args: object, **kwargs: object) -> None:
        return None


class _FakeComputeClient:
    """Records calls and returns a preset result or raises a preset error."""

    def __init__(
        self,
        result: ComputeResult | None = None,
        error: Exception | None = None,
    ):
        self.result = result
        self.error = error
        self.calls: list[tuple[str, str, int]] = []

    async def run(self, session_id: str, command: str, timeout: int) -> ComputeResult:
        self.calls.append((session_id, command, timeout))
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result


async def _invoke(
    tool,
    *,
    result: ComputeResult | None = None,
    error: Exception | None = None,
    compute_enabled: bool = True,
    settings: object | None = None,
    pyvisor_session_id: str = PYVISOR_SESSION_ID,
    **kwargs: object,
) -> tuple[dict, ChatDataRuntime, _FakeComputeClient, _FakeAudit, Outbox]:
    outbox = Outbox()
    audit = _FakeAudit()
    client = _FakeComputeClient(result=result, error=error)
    deps = ChatDataRuntime(
        session_factory=None,  # type: ignore[arg-type]
        settings=settings if settings is not None else SimpleNamespace(),
        session_id=5,
        pyvisor_session_id=pyvisor_session_id if compute_enabled else None,
        approvals=None,  # type: ignore[arg-type]
        outbox=outbox,
        audit=audit,
        compute_enabled=compute_enabled,
        compute_client=client if compute_enabled else None,
    )
    ctx = SimpleNamespace(deps=deps)
    result = await tool(ctx, **kwargs)
    assert isinstance(result, SandboxToolResult)
    payload = result.model_dump()
    return payload, deps, client, audit, outbox


def _completed(stdout: str = "4\n", exit_code: int = 0) -> ComputeResult:
    return ComputeResult(
        status="completed",
        exit_code=exit_code,
        stdout=stdout,
        stderr="",
        truncated=False,
        job_id="j1",
    )


async def _drain(outbox: Outbox) -> list[dict]:
    frames = []
    while not outbox._queue.empty():
        frames.append(await outbox.get())
    return frames


# ---- enablement + allowlist --------------------------------------------------


def test_sandbox_tools_are_allowlisted_and_run_compute_is_gone() -> None:
    # AC.1: the four tools must be allowlisted so a data-capable build registers
    # them without tripping the fail-closed guard, and run_compute is gone.
    for name in ("list_dir", "read_file", "write_file", "run_bash_cmd"):
        assert name in DATA_TOOL_ALLOWLIST
    assert "list_source_artifacts" not in DATA_TOOL_ALLOWLIST
    for name in (
        "finalize_ledger_analysis",
        "finalize_source_reconciliation",
        "accept_analysis_result",
    ):
        assert name not in DATA_TOOL_ALLOWLIST
    assert "run_compute" not in DATA_TOOL_ALLOWLIST


def test_the_legacy_compute_flag_picks_the_run_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``compute_enabled`` picks Pyvisor or Pyodide; neither is off (#0419)."""
    configure_codex(monkeypatch)
    on = agent_mod.build_agent(tools_enabled=True, compute_enabled=True)
    off = agent_mod.build_agent(tools_enabled=True, compute_enabled=False)
    assert on is not None and off is not None
    on_names = set(on._function_toolset.tools.keys())
    off_names = set(off._function_toolset.tools.keys())
    for name in ("list_dir", "read_file", "write_file"):
        assert name in on_names and name in off_names
    assert "run_bash_cmd" in on_names and "run_python" in off_names
    assert agent_mod.no_forbidden_tools(on) is True
    assert agent_mod.no_forbidden_tools(off) is True


def test_sandbox_tools_expose_the_shared_typed_result_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_codex(monkeypatch)
    agent = agent_mod.build_agent(tools_enabled=True, compute_enabled=True)
    assert agent is not None
    for name in ("list_dir", "read_file", "write_file", "run_bash_cmd"):
        tool = agent._function_toolset.tools[name]
        schema = tool.function_schema.return_schema
        assert schema is not None
        properties = schema["properties"]
        assert "content" in properties
        assert "stdout" not in properties
        assert "ok" in properties and "guidance" in properties
    read_schema = agent._function_toolset.tools["read_file"].function_schema.json_schema
    assert read_schema["properties"]["start_line"]["description"]
    assert read_schema["properties"]["line_limit"]["description"]


def test_register_data_tools_compute_gating(monkeypatch: pytest.MonkeyPatch) -> None:
    class _AnyAgent:
        def __init__(self) -> None:
            self.tools: list[str] = []

        def tool(self, fn: object | None = None, **_kwargs: object):
            def register(value: object) -> object:
                self.tools.append(getattr(value, "__name__", "?"))
                return value

            return register(fn) if fn is not None else register

    # This structural double exercises registration gating only; schema contract
    # installation is covered separately with a real Pydantic AI agent.
    monkeypatch.setattr(
        agent_tools_mod,
        "_apply_model_parameter_contracts",
        lambda _agent, **_kwargs: None,
    )
    agent = _AnyAgent()
    register_data_tools(agent)  # type: ignore[arg-type]
    for name in (
        "sandbox_capabilities",
        "list_dir",
        "read_file",
        "write_file",
        "run_python",
    ):
        assert name in agent.tools
    assert "run_bash_cmd" not in agent.tools
    register_data_tools(agent, compute_enabled=True)  # type: ignore[arg-type]
    for name in (
        "sandbox_capabilities",
        "list_dir",
        "read_file",
        "write_file",
        "run_bash_cmd",
    ):
        assert name in agent.tools


# ---- list_dir (AC.2) ---------------------------------------------------------


def test_list_dir_model_facing_contract_is_concise_and_complete() -> None:
    description = inspect.getdoc(list_dir) or ""
    assert "persistent session working directory" in description
    assert "literal directory path" in description
    assert "locate prior files" in description
    assert "canonical ``content``" in description and "truncated" in description
    assert "run_bash_cmd" in description
    assert "Backslash-quoted" not in description
    assert "Audited" not in description and "approval" not in description


async def test_list_dir_runs_ls_and_returns_listing() -> None:
    listing = "total 8\n-rw-r--r-- 1 u g 12 Jan 1 data.json\n"
    payload, _deps, client, audit, outbox = await _invoke(
        list_dir, path=".", result=_completed(stdout=listing)
    )
    assert payload["ok"] is True
    assert payload["content"] == listing
    # The constructed command is an ls-based listing; path is shell-quoted.
    command = client.calls[0][1]
    assert command.startswith("ls -la -- ")
    # The exact session id is threaded through to the client (AC.6).
    assert client.calls[0][0] == PYVISOR_SESSION_ID
    start = audit.starts[0]
    assert start["tool_name"] == "list_dir" and start["kind"] == "read"
    frames = await _drain(outbox)
    assert any(f["type"] == "tool" and f["tool"] == "list_dir" for f in frames)
    assert any(f["type"] == "tool_result" and f.get("ok") is True for f in frames)


async def test_list_dir_can_rediscover_application_inputs() -> None:
    path = "/workspace/inputs/ledger_0123456789abcdef0123456789abcdef.jsonl"
    payload, _deps, _client, _audit, _outbox = await _invoke(
        list_dir,
        path="/workspace/inputs",
        result=_completed(stdout=f"{path}\n"),
    )
    assert payload["ok"] is True
    assert path in payload["content"]


# ---- sandbox_capabilities ----------------------------------------------------


async def test_sandbox_capabilities_reports_live_versioned_manifest() -> None:
    image = {
        "format_version": 1,
        "python": {"implementation": "CPython", "version": "3.13.14"},
        "packages": {"numpy": "2.3.0"},
        "shell_utilities": ["bash", "coreutils"],
    }
    payload, _deps, client, audit, _outbox = await _invoke(
        sandbox_capabilities,
        result=_completed(stdout=json.dumps(image)),
        settings=SimpleNamespace(
            pyvisor_max_command_len=321,
            pyvisor_default_timeout_seconds=11,
            pyvisor_max_timeout_seconds=67,
            pyvisor_read_file_max_chars=456,
            pyvisor_max_file_bytes=789,
        ),
    )
    assert payload["ok"] is True
    manifest = json.loads(payload["content"])
    assert manifest["image"] == image
    assert manifest["working_directory"] == "/workspace"
    assert manifest["network"] == "disabled"
    assert manifest["limits"] == {
        "command_chars": 321,
        "default_timeout_seconds": 11,
        "max_timeout_seconds": 67,
        "max_file_bytes": 789,
        "read_file_max_chars": 456,
    }
    assert client.calls == [
        (PYVISOR_SESSION_ID, "cat -- /etc/pyvisor-sandbox-image.json", 11)
    ]
    assert audit.starts[0]["tool_name"] == "sandbox_capabilities"


async def test_sandbox_capabilities_rejects_unknown_manifest_version() -> None:
    payload, _deps, _client, _audit, _outbox = await _invoke(
        sandbox_capabilities, result=_completed(stdout='{"format_version": 99}')
    )
    assert payload["ok"] is False
    assert payload["content"] == ""
    assert "unsupported format version" in payload["error"]


# ---- read_file (AC.3) --------------------------------------------------------


async def test_read_file_returns_content_within_cap() -> None:
    payload, _deps, client, _audit, _outbox = await _invoke(
        read_file,
        path="data.json",
        result=_completed(stdout='{"a": 1}\n'),
        settings=SimpleNamespace(pyvisor_read_file_max_chars=10),
    )
    assert payload["ok"] is True
    assert payload["content"] == '{"a": 1}\n'
    assert payload["truncated"] is False
    assert client.calls[0][1].startswith("cat ")


async def test_read_file_clips_oversized_content_and_guides() -> None:
    # Content longer than the client-side cap must be clipped with
    # truncated:true + run_bash_cmd guidance (AC.3).
    payload, _deps, _client, _audit, _outbox = await _invoke(
        read_file,
        path="big.txt",
        result=_completed(stdout="x" * 40),
        settings=SimpleNamespace(pyvisor_read_file_max_chars=10),
    )
    assert payload["ok"] is True
    assert payload["truncated"] is True
    assert payload["content"] == "x" * 10
    assert payload["content"] == "x" * 10
    guidance = str(payload["guidance"])
    assert "run_bash_cmd" in guidance and "sed -n" in guidance


async def test_read_file_surfaces_pyvisor_truncation() -> None:
    # Pyvisor's own output cap (result.truncated) also flips truncated:true.
    payload, *_rest = await _invoke(
        read_file,
        path="f.txt",
        result=ComputeResult("completed", 0, "head...tail", "", True, "j1"),
        settings=SimpleNamespace(pyvisor_read_file_max_chars=10),
    )
    assert payload["truncated"] is True
    assert "run_bash_cmd" in str(payload["guidance"])


async def test_read_file_reads_a_bounded_line_range_with_continuation() -> None:
    payload, _deps, client, _audit, _outbox = await _invoke(
        read_file,
        path="ledger.jsonl",
        start_line=3,
        line_limit=2,
        result=_completed(stdout="third\nfourth\n"),
    )
    assert client.calls[0][1] == "sed -n '3,4p' -- ledger.jsonl"
    assert payload["content"] == "third\nfourth\n"
    assert payload["start_line"] == 3
    assert payload["lines_returned"] == 2
    assert payload["next_line"] == 5
    assert payload["eof"] is False


async def test_read_file_line_ranges_reconstruct_unicode_crlf_content() -> None:
    content = "one\r\ntwo €\r\nthree\r\n"
    first, *_ = await _invoke(
        read_file,
        path="data.txt",
        start_line=1,
        line_limit=2,
        result=_completed(stdout="one\r\ntwo €\r\n"),
    )
    second, *_ = await _invoke(
        read_file,
        path="data.txt",
        start_line=first["next_line"],
        line_limit=2,
        result=_completed(stdout="three\r\n"),
    )
    assert first["content"] + second["content"] == content
    assert first["next_line"] == 3
    assert second["next_line"] is None and second["eof"] is True


async def test_read_file_rejects_invalid_range_before_network() -> None:
    for kwargs, expected in (
        ({"start_line": 0}, "start_line"),
        ({"start_line": True}, "start_line"),
        ({"line_limit": 0}, "line_limit"),
        ({"line_limit": MAX_READ_FILE_LINES + 1}, "line_limit"),
        ({"line_limit": "two"}, "line_limit"),
    ):
        payload, _deps, client, _audit, _outbox = await _invoke(
            read_file, path="data.txt", result=_completed(), **kwargs
        )
        assert payload["ok"] is False
        assert expected in payload["error"]
        assert client.calls == []


async def test_read_file_truncation_does_not_advertise_unsafe_continuation() -> None:
    payload, *_ = await _invoke(
        read_file,
        path="data.txt",
        start_line=1,
        line_limit=2,
        result=_completed(stdout="one\ntwo\n", exit_code=0),
        settings=SimpleNamespace(pyvisor_read_file_max_chars=5),
    )
    assert payload["truncated"] is True
    assert payload["next_line"] is None and payload["eof"] is False


async def test_read_file_never_leaks_content_beyond_the_cap() -> None:
    suffix = "SECRET-SUFFIX-OUTSIDE-THE-CAP"
    payload, *_rest = await _invoke(
        read_file,
        path="big.txt",
        result=_completed(stdout=("x" * 10) + suffix),
        settings=SimpleNamespace(pyvisor_read_file_max_chars=10),
    )
    serialized = json.dumps(payload)
    assert payload["content"] == "x" * 10
    assert suffix not in serialized


async def test_file_paths_are_literal_operands() -> None:
    for tool, prefix in ((list_dir, "ls -la -- "), (read_file, "cat -- ")):
        _payload, _deps, client, _audit, _outbox = await _invoke(
            tool, path="-not-an-option with spaces;$x", result=_completed()
        )
        assert client.calls[0][1].startswith(prefix)
        assert client.calls[0][1].endswith("'-not-an-option with spaces;$x'")


async def test_file_commands_obey_pre_network_length_bound() -> None:
    for tool in (list_dir, read_file):
        payload, _deps, client, _audit, outbox = await _invoke(
            tool,
            path="x" * 100,
            result=_completed(),
            settings=SimpleNamespace(pyvisor_max_command_len=20),
        )
        assert payload["ok"] is False
        assert "too long" in payload["error"]
        assert client.calls == []
        frames = await _drain(outbox)
        assert frames[-1]["type"] == "tool_result"
        assert frames[-1]["ok"] is False


async def test_file_command_at_the_length_limit_reaches_the_sandbox() -> None:
    for tool, prefix in ((list_dir, "ls -la -- "), (read_file, "cat -- ")):
        path = "file name;$x"
        command_len = len(f"{prefix}{path!r}")
        # ``shlex.quote`` uses single quotes for this path, matching ``repr``.
        payload, _deps, client, _audit, _outbox = await _invoke(
            tool,
            path=path,
            result=_completed(),
            settings=SimpleNamespace(pyvisor_max_command_len=command_len),
        )
        assert payload["ok"] is True
        assert len(client.calls[0][1]) == command_len


# ---- write_file (AC.4) -------------------------------------------------------


async def test_write_file_uses_base64_pipe_and_reports_bytes() -> None:
    content = '{"payee": "a", "amount": "1.23"}'
    payload, _deps, client, _audit, _outbox = await _invoke(
        write_file, path="data.json", content=content, result=_completed(exit_code=0)
    )
    assert payload["ok"] is True
    assert payload["path"] == "data.json"
    assert payload["bytes_written"] == len(content.encode("utf-8"))
    command = client.calls[0][1]
    # Content is base64-embedded; parent and total-byte guards precede it.
    assert "mkdir -p" in command and "base64 -d" in command
    assert payload["append"] is False
    assert client.calls[0][0] == PYVISOR_SESSION_ID


async def test_write_file_rejects_over_cap_without_network() -> None:
    # Bump down the command bound so the exact content cap is tiny; content
    # above it must be a clean JSON rejection with no client call (AC.4).
    content = "x" * 50
    payload, _deps, client, _audit, _outbox = await _invoke(
        write_file,
        path=".",
        content=content,
        settings=SimpleNamespace(pyvisor_max_command_len=60),
    )
    assert payload["ok"] is False
    assert "too large" in payload["error"]
    assert client.calls == []


async def test_write_file_rejects_multibyte_over_wire_bound() -> None:
    # A char-count cap isn't enough: base64 expands UTF-8 bytes, so multi-byte
    # content near the char cap must still be rejected cleanly before the
    # network when the encoded command would exceed the bound (reviewer MEDIUM).
    content = "\u20ac" * 40  # 40 chars but 120 UTF-8 bytes (~160 base64 chars)
    payload, _deps, client, _audit, _outbox = await _invoke(
        write_file,
        path=".",
        content=content,
        settings=SimpleNamespace(pyvisor_max_command_len=250),
    )
    assert payload["ok"] is False
    assert "command is" in payload["error"]
    assert client.calls == []


async def test_write_file_rejects_over_file_byte_cap_without_network() -> None:
    payload, _deps, client, _audit, _outbox = await _invoke(
        write_file,
        path="staged/data.json",
        content="\u20ac" * 40,
        settings=SimpleNamespace(
            pyvisor_max_command_len=1_000, pyvisor_max_file_bytes=100
        ),
    )
    assert payload["ok"] is False
    assert "120 bytes; max 100" in payload["error"]
    assert client.calls == []


async def test_write_file_appends_bounded_chunks_for_large_artifacts() -> None:
    artifact = json.dumps(
        {
            "pages": [
                {
                    "page": page,
                    "entries": ["ledger row"] * 8,
                    "total": "12.34",
                    "currency": "€",
                }
                for page in range(1, 9)
            ]
        },
        ensure_ascii=False,
    )
    chunks = [artifact[index : index + 90] for index in range(0, len(artifact), 90)]
    assert len(artifact.encode("utf-8")) > 500
    client_commands: list[str] = []
    for index, chunk in enumerate(chunks):
        payload, _deps, client, _audit, _outbox = await _invoke(
            write_file,
            path="staged/pages.json",
            content=chunk,
            append=index > 0,
            result=_completed(),
            settings=SimpleNamespace(
                pyvisor_max_command_len=500, pyvisor_max_file_bytes=10_000
            ),
        )
        assert payload["ok"] is True and payload["append"] is (index > 0)
        client_commands.append(client.calls[0][1])
    assert '> "$path"' in client_commands[0]
    assert all('>> "$path"' in command for command in client_commands[1:])
    assert all(
        "mkdir -p" in command and "-le 10000" in command for command in client_commands
    )
    encoded = [
        command.split("| base64 -d")[0].split("'")[-2] for command in client_commands
    ]
    # Decoding the emitted chunks models reading the staged file back: byte-for-
    # byte, they reconstruct the ledger-sized JSON artifact after the ordered
    # overwrite + appends.
    assert (
        "".join(base64.b64decode(value).decode("utf-8") for value in encoded)
        == artifact
    )


# ---- run_bash_cmd (AC.5) -----------------------------------------------------


async def test_run_bash_cmd_success_returns_structured_result() -> None:
    payload, _deps, client, audit, outbox = await _invoke(
        run_bash_cmd,
        command="print_rows()",
        result=_completed(stdout='{"amount":"12.34"}\n', exit_code=0),
    )
    assert payload["ok"] is True
    assert payload["status"] == "completed"
    assert payload["exit_code"] == 0
    assert payload["content"] == '{"amount":"12.34"}\n'
    assert payload["guidance"] is None
    # The globally-unique session id is passed; default timeout applied.
    assert client.calls == [
        (PYVISOR_SESSION_ID, "print_rows()", 30),
    ]
    start = audit.starts[0]
    assert start["tool_name"] == "run_bash_cmd" and start["kind"] == "read"
    assert start["args"] == {
        "command": "print_rows()",
        "timeout_seconds": None,
    }
    frames = await _drain(outbox)
    assert any(f["type"] == "tool" and f["tool"] == "run_bash_cmd" for f in frames)
    assert any(f["type"] == "tool_result" and f.get("ok") is True for f in frames)


async def test_run_bash_cmd_passes_explicit_timeout() -> None:
    _payload, _deps, client, _audit, _outbox = await _invoke(
        run_bash_cmd, command="slow()", timeout_seconds=45, result=_completed()
    )
    assert client.calls == [
        (PYVISOR_SESSION_ID, "slow()", 45),
    ]


async def test_run_bash_cmd_rejects_invalid_bounds() -> None:
    # Empty command and an out-of-range timeout are rejected before any request.
    for bad in (
        {"command": "", "timeout": None},
        {"command": "   ", "timeout": None},
        {"command": "x" * 9000, "timeout": None},
        {"command": "ok", "timeout": 0},
        {"command": "ok", "timeout": 999},
    ):
        payload, _deps, client, audit, _outbox = await _invoke(
            run_bash_cmd, command=bad["command"], timeout_seconds=bad["timeout"]
        )
        assert payload["ok"] is False
        assert payload["error"]
        assert client.calls == []
        assert audit.starts[0]["args"] == {
            "command": bad["command"],
            "timeout_seconds": bad["timeout"],
        }


async def test_run_bash_cmd_disabled_when_not_enabled() -> None:
    payload, _deps, client, _audit, _outbox = await _invoke(
        run_bash_cmd, command="print(1)", compute_enabled=False
    )
    assert payload["ok"] is False
    assert "not configured" in payload["error"]
    assert client.calls == []


async def test_run_bash_cmd_busy_gives_retry_guidance() -> None:
    payload, _deps, client, _audit, _outbox = await _invoke(
        run_bash_cmd, command="print(1)", error=PyvisorBusyError("busy")
    )
    assert payload["ok"] is False
    assert "retry" in str(payload.get("guidance", ""))
    # Still audited as a started read even though it errored.
    assert client.calls == [(PYVISOR_SESSION_ID, "print(1)", 30)]


async def test_run_bash_cmd_poll_timeout_gives_guidance() -> None:
    payload, _deps, _client, _audit, _outbox = await _invoke(
        run_bash_cmd,
        command="print(1)",
        error=PyvisorPollTimedOutError("did not finish"),
    )
    assert payload["ok"] is False
    assert "timeout_seconds" in str(payload.get("guidance", ""))


async def test_run_bash_cmd_not_found_gives_on_demand_guidance() -> None:
    # AC.5: a 404 (session not found) is the runtime signal for the lazy-creation
    # assumption, with its own retry guidance.
    payload, _deps, _client, _audit, _outbox = await _invoke(
        run_bash_cmd, command="print(1)", error=PyvisorNotFoundError("nope")
    )
    assert payload["ok"] is False
    guidance = str(payload.get("guidance", ""))
    assert "created on demand" in guidance and "retry" in guidance


async def test_run_bash_cmd_unavailable_error() -> None:
    payload, _deps, _client, _audit, _outbox = await _invoke(
        run_bash_cmd,
        command="print(1)",
        error=PyvisorUnavailableError("could not reach service"),
    )
    assert payload["ok"] is False
    assert "could not reach" in payload["error"]


async def test_run_bash_cmd_unexpected_error_is_clean() -> None:
    payload, _deps, _client, _audit, _outbox = await _invoke(
        run_bash_cmd, command="print(1)", error=RuntimeError("boom")
    )
    assert payload["ok"] is False
    assert "boom" in payload["error"]


async def test_run_bash_cmd_nonzero_exit_guidance() -> None:
    payload, *_rest = await _invoke(
        run_bash_cmd,
        command="bad",
        result=ComputeResult("completed", 1, "", "Traceback\n", False, "j1"),
    )
    assert payload["ok"] is False
    assert payload["exit_code"] == 1
    assert "non-zero" in str(payload.get("guidance", ""))


async def test_run_bash_cmd_timed_out_guidance() -> None:
    payload, *_rest = await _invoke(
        run_bash_cmd,
        command="slow",
        result=ComputeResult("timed_out", None, "", "", False, "j1"),
    )
    assert payload["ok"] is False
    assert "timeout_seconds" in str(payload.get("guidance", ""))


async def test_run_bash_cmd_runtime_error_guidance() -> None:
    payload, *_rest = await _invoke(
        run_bash_cmd,
        command="x",
        result=ComputeResult("runtime_error", None, "", "sandbox died", False, "j1"),
    )
    assert payload["ok"] is False
    assert payload["status"] == "runtime_error"
    assert "retry" in str(payload.get("guidance", ""))


@pytest.mark.parametrize(
    "result",
    [
        ComputeResult("cancelled", None, "", "", False, "j1"),
        ComputeResult("unknown", None, "", "", False, "j1"),
    ],
)
async def test_terminal_failures_emit_failed_result_frames(
    result: ComputeResult,
) -> None:
    payload, _deps, _client, _audit, outbox = await _invoke(
        run_bash_cmd, command="bad", result=result
    )
    assert payload["ok"] is False
    frames = await _drain(outbox)
    assert frames[-1]["type"] == "tool_result"
    assert frames[-1]["ok"] is False


async def test_write_file_only_reports_bytes_after_zero_exit() -> None:
    payload, _deps, _client, _audit, _outbox = await _invoke(
        write_file,
        path="data.json",
        content="data",
        result=_completed(exit_code=1),
    )
    assert payload["ok"] is False
    assert payload["bytes_written"] is None


@pytest.mark.parametrize("tool", [list_dir, read_file, write_file])
async def test_file_tools_report_terminal_command_failures(tool) -> None:
    kwargs: dict[str, object] = {"path": "data.txt"}
    if tool is write_file:
        kwargs["content"] = "data"
    payload, _deps, _client, _audit, outbox = await _invoke(
        tool,
        result=_completed(exit_code=1),
        **kwargs,
    )
    assert payload["ok"] is False
    frames = await _drain(outbox)
    result_frame = frames[-1]
    assert result_frame["type"] == "tool_result"
    assert result_frame["ok"] is False
    # The API persists this exact frame as activity; the next turn must see it
    # as a failed command, never a successful sandbox action.
    from app.chat_service import _activity_line

    assert _activity_line(result_frame).endswith("-> failed")


async def test_run_bash_cmd_truncated_flag_surfaced() -> None:
    payload, *_rest = await _invoke(
        run_bash_cmd,
        command="big",
        result=ComputeResult("completed", 0, "head...tail", "", True, "j1"),
    )
    assert payload["truncated"] is True


# ---- session reuse (AC.6) ----------------------------------------------------


async def test_same_session_id_across_calls() -> None:
    # The first of the four tools passes the unique id and every subsequent call
    # uses the same one — no provisioning step, reuse only.
    deps = ChatDataRuntime(
        session_factory=None,  # type: ignore[arg-type]
        settings=SimpleNamespace(),
        session_id=5,
        pyvisor_session_id=PYVISOR_SESSION_ID,
        approvals=None,  # type: ignore[arg-type]
        outbox=Outbox(),
        audit=_FakeAudit(),
        compute_enabled=True,
        compute_client=_FakeComputeClient(result=_completed(stdout="a\nb\n")),
    )
    ctx = SimpleNamespace(deps=deps)
    for _ in range(2):
        await list_dir(ctx, path=".")
    calls = deps.compute_client.calls  # type: ignore[union-attr]
    assert calls == [
        (PYVISOR_SESSION_ID, calls[0][1], 30),
        (PYVISOR_SESSION_ID, calls[1][1], 30),
    ]
    assert calls[0][0] == calls[1][0] == PYVISOR_SESSION_ID
    # The client exposes only ``run`` (no ensure/provision path is possible).
    assert not hasattr(deps.compute_client, "ensure_session")  # type: ignore[union-attr]


# ---- persona (AC.8) ----------------------------------------------------------


def test_persona_describes_shell_environment() -> None:
    # Cross-tool policy is intentionally separate from mechanics; the relevant
    # tool contracts describe the durable environment and bounded continuation.
    shell_contract = run_bash_cmd.__doc__ or ""
    file_contract = read_file.__doc__ or ""
    assert "durable, no-network sandbox" in shell_contract
    assert "start_line" in file_contract
    assert "next_line" in file_contract


# ---- published input files are previewed, never paged (#0233) ----------------

_INPUT_PATH = f"{INPUT_DIRECTORY}/forecast_{'a' * 32}.jsonl"


async def test_read_file_previews_a_published_input_without_a_limit() -> None:
    payload, _deps, client, _audit, _outbox = await _invoke(
        read_file,
        path=_INPUT_PATH,
        result=_completed(stdout='{"record_type":"transaction"}\n'),
    )
    assert client.calls[0][1] == (
        f"sed -n '1,{MAX_INPUT_PREVIEW_LINES}p' -- {_INPUT_PATH}"
    )
    assert payload["ok"] is True
    # A preview has no next page; advertising one would invite the paging this
    # bound refuses.
    assert payload["next_line"] is None
    assert "run_bash_cmd" in str(payload["guidance"])


async def test_read_file_refuses_to_page_a_published_input() -> None:
    for kwargs in (
        {"start_line": MAX_INPUT_PREVIEW_LINES + 1},
        {"line_limit": MAX_INPUT_PREVIEW_LINES + 1},
        {"start_line": 101, "line_limit": 500},
    ):
        payload, _deps, client, _audit, _outbox = await _invoke(
            read_file, path=_INPUT_PATH, result=_completed(), **kwargs
        )
        assert payload["ok"] is False
        assert "run_bash_cmd" in payload["error"]
        assert client.calls == []


async def test_read_file_bound_applies_only_to_published_inputs() -> None:
    payload, _deps, client, _audit, _outbox = await _invoke(
        read_file,
        path="/workspace/notes.jsonl",
        start_line=101,
        line_limit=500,
        result=_completed(stdout="row\n"),
    )
    assert payload["ok"] is True
    assert client.calls[0][1] == "sed -n '101,600p' -- /workspace/notes.jsonl"
